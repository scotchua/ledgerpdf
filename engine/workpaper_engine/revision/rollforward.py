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

import pikepdf
from pikepdf import Dictionary, Name
import pypdfium2 as pdfium

from .. import binder as binder_mod
from .. import session_store
from ..geometry import PageGeom
from ..pdf_snapshot import read_pdf_snapshot
from .descriptors import RevisionInputError, _image_stream_sha256, _page_geometry
from .diff_engine import compare_aligned_pair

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


def _canon_preview_digest(before_sha: str, after_sha: str, items: list[dict[str, Any]]) -> str:
    """Compute tamper-evident SHA-256 over the FULL canonical preview contents (RF-8)."""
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
            "payload": it.get("payload"),
        })
    blob = json.dumps(
        _normalize_for_digest({
            "beforeSha256": str(before_sha).lower(),
            "afterSha256": str(after_sha).lower(),
            "items": canonical_items,
        }),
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


def _page_identity_signature(pdf_bytes: bytes, pikepdf_doc: pikepdf.Pdf, page_idx: int) -> tuple[str, str]:
    """Content-only page identity (normalized native text hash + image stream hash)."""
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
    img_hash = _image_stream_sha256(pikepdf_doc.pages[page_idx].obj)
    return text_hash, img_hash


def _verify_prior_binder_matches_before(
    prior_binder_path: str | Path,
    prior_session: dict[str, Any],
    before_pdf_path: str | Path,
    expected_before_sha256: str,
    expected_before_page_count: int,
) -> None:
    """Verify the prior binder's pages match the compared 'before' PDF in order (RF-6)."""
    b_bytes, b_sha = read_pdf_snapshot(str(before_pdf_path), operation="Verify rollforward before PDF")
    if b_sha != expected_before_sha256.lower():
        raise RevisionInputError("SOURCE_CHANGED", "The 'before' PDF changed since alignment.")
    pb_bytes, _pb_sha = read_pdf_snapshot(str(prior_binder_path), operation="Verify prior binder PDF")

    with pikepdf.open(BytesIO(b_bytes), attempt_recovery=False) as b_pdf, \
         pikepdf.open(BytesIO(pb_bytes), attempt_recovery=False) as pb_pdf:
        if len(b_pdf.pages) != expected_before_page_count:
            raise RevisionInputError("PRIOR_BINDER_MISMATCH", "Before PDF page count disagrees with alignment.")
        if len(pb_pdf.pages) != expected_before_page_count:
            raise RevisionInputError(
                "PRIOR_BINDER_MISMATCH",
                f"Prior binder has {len(pb_pdf.pages)} pages, expected {expected_before_page_count} matching the before PDF.",
            )

        sess_pages = prior_session.get("pages", [])
        if len(sess_pages) != expected_before_page_count:
            raise RevisionInputError(
                "PRIOR_BINDER_MISMATCH",
                f"Prior binder session lists {len(sess_pages)} pages, expected {expected_before_page_count}.",
            )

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

        # Page-by-page content identity verification (catches different/reordered binders even without fingerprints).
        for idx in range(expected_before_page_count):
            b_txt, b_img = _page_identity_signature(b_bytes, b_pdf, idx)
            p_txt, p_img = _page_identity_signature(pb_bytes, pb_pdf, idx)
            if b_txt and p_txt and b_txt != p_txt:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} content does not match before PDF page {idx + 1}.",
                )
            if (not b_txt and b_img) and p_img != b_img:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder image page {idx + 1} does not match before PDF page {idx + 1}.",
                )
            if bool(b_txt) != bool(p_txt):
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} text presence does not match before PDF page {idx + 1}.",
                )


def _compute_changed_before_pages(
    alignment: dict[str, Any],
    before_pdf_path: str | Path,
    after_pdf_path: str | Path,
) -> set[int]:
    """Compute changed 'before' pages directly across every matched pair (RF-7)."""
    changed: set[int] = set()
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
            )
            if diff.get("verdict") != "unchanged":
                changed.add(bi)
        except Exception:
            # Fail conservative: if we cannot prove unchanged, treat as changed!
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


def _extract_numeric_seq(item_id: str) -> int:
    parts = str(item_id).rsplit("_", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return int(parts[1])
    return 0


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

    # RF-6: Tie prior binder to the compared "before" PDF.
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

    # RF-7: Compute changed pages directly from the matched PDF pairs whenever paths are available.
    computed_changed: set[int] = set()
    if before_pdf_path is not None and after_pdf_path is not None:
        computed_changed = _compute_changed_before_pages(alignment, before_pdf_path, after_pdf_path)
    changed_pages = computed_changed | set(changed_before_pages or ())

    # Map prior page ID -> physical 0-based page index
    pages = sess.get("pages", [])
    page_id_to_idx: dict[str, int] = {}
    for idx, p in enumerate(pages):
        pid = p.get("id")
        if pid is not None:
            page_id_to_idx[str(pid)] = idx

    by_before: dict[int, dict[str, Any]] = {}
    for m in alignment.get("mappings", []):
        by_before[int(m["beforePage"])] = m
    ambiguous_before = {int(u["beforePage"]) for u in alignment.get("unresolved", []) if u.get("side") == "before"}
    graphic_assets: dict[str, Any] = sess.get("graphicAssets") or {}

    items: list[dict[str, Any]] = []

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
        rot_delta = int(m.get("rotationDelta", 0))
        if m.get("needsReview"):
            return "uncertain", "target_alignment_needs_review", int(m["afterPage"]), rot_delta
        if check_changed and before_idx in changed_pages:
            return "uncertain", "page_content_changed_fresh_corroboration_required", int(m["afterPage"]), rot_delta
        return "transferable", "target_aligned_high_confidence", int(m["afterPage"]), rot_delta

    # 1. Bookmarks (`UserBookmark[]`)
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
            "payload": bm,
        })

    # 2. Review marks (`Mark[]`)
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
        items.append({
            "itemId": f"mark:{mk.get('id', i)}",
            "kind": "mark",
            "label": str(mk.get("text") or mk.get("note") or f"{mk_kind} mark on p.{(b_idx or 0) + 1}")[:120],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp,
            "afterPoint": ap,
            "classification": cls,
            "reason": reason,
            "payload": mk,
        })

    # 3. Cross-reference links (`Link[]`) — RF-4: read `rect` and `target`, never default!
    for i, lnk in enumerate(sess.get("links") or []):
        b_from = page_id_to_idx.get(str(lnk.get("page", "")))
        b_to = page_id_to_idx.get(str(lnk.get("target", "")))
        rect = lnk.get("rect")
        if not _is_valid_rect(rect):
            items.append({
                "itemId": f"link:{lnk.get('id', i)}",
                "kind": "link",
                "label": str(lnk.get("label") or f"Cross-reference {i + 1}")[:120],
                "beforePage": b_from,
                "afterPage": None,
                "targetBeforePage": b_to,
                "targetAfterPage": None,
                "rotationDelta": 0,
                "beforeRect": None,
                "afterRect": None,
                "classification": "unsupported",
                "reason": "missing_or_invalid_link_rect",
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
            "label": str(lnk.get("label") or f"Cross-reference p.{(b_from or 0) + 1} -> p.{(b_to or 0) + 1}")[:120],
            "beforePage": b_from,
            "afterPage": a_from,
            "targetBeforePage": b_to,
            "targetAfterPage": a_to,
            "rotationDelta": rot1,
            "beforeRect": b_rect,
            "afterRect": a_rect,
            "classification": cls,
            "reason": reason,
            "payload": lnk,
        })

    # 4. Calculator tapes (`Tape[]`) — RF-3 & RF-7
    for i, tape in enumerate(sess.get("tapes") or []):
        b_idx = page_id_to_idx.get(str(tape.get("page", "")))
        unsupported = None if _is_valid_point(tape.get("nx"), tape.get("ny")) else "invalid_tape_coordinates"
        cls, reason, a_idx, rot = _classify_target(b_idx, force_unsupported=unsupported, check_changed=True)
        bp = [float(tape["nx"]), float(tape["ny"])] if _is_valid_point(tape.get("nx"), tape.get("ny")) else None
        ap = list(_rotate_normalized_point(bp[0], bp[1], rot)) if (bp is not None and a_idx is not None) else None
        items.append({
            "itemId": f"tape:{tape.get('id', i)}",
            "kind": "tape",
            "label": str(tape.get("title") or f"Calculator tape ({len(tape.get('entries') or [])} lines)")[:120],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp,
            "afterPoint": ap,
            "classification": cls,
            "reason": reason,
            "payload": tape,
        })

    # 5. Drawn shapes (`Shape[]`) — RF-3 & RF-7
    for i, sh in enumerate(sess.get("shapes") or []):
        sh_kind = str(sh.get("kind", ""))
        b_idx = page_id_to_idx.get(str(sh.get("page", "")))
        unsupported = None
        if sh_kind not in _VALID_SHAPE_KINDS:
            unsupported = f"unsupported_shape_kind:{sh_kind}"
        elif not (_is_valid_point(sh.get("nx"), sh.get("ny")) and _is_valid_point(sh.get("nx2"), sh.get("ny2"))):
            unsupported = "invalid_shape_coordinates"
        cls, reason, a_idx, rot = _classify_target(b_idx, force_unsupported=unsupported, check_changed=True)
        bp1 = [float(sh["nx"]), float(sh["ny"])] if unsupported is None or _is_valid_point(sh.get("nx"), sh.get("ny")) else None
        bp2 = [float(sh["nx2"]), float(sh["ny2"])] if unsupported is None or _is_valid_point(sh.get("nx2"), sh.get("ny2")) else None
        ap1 = list(_rotate_normalized_point(bp1[0], bp1[1], rot)) if (bp1 is not None and a_idx is not None) else None
        ap2 = list(_rotate_normalized_point(bp2[0], bp2[1], rot)) if (bp2 is not None and a_idx is not None) else None
        items.append({
            "itemId": f"shape:{sh.get('id', i)}",
            "kind": "shape",
            "label": str(sh.get("text") or sh.get("note") or f"{sh_kind} shape on p.{(b_idx or 0) + 1}")[:120],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp1,
            "afterPoint": ap1,
            "beforePoint2": bp2,
            "afterPoint2": ap2,
            "classification": cls,
            "reason": reason,
            "payload": sh,
        })

    # 6. Graphic stamp palette definitions (`GraphicStamp[]`) — RF-3
    for i, gs in enumerate(sess.get("graphicStamps") or []):
        aid = str(gs.get("assetId", ""))
        has_asset = aid in graphic_assets
        items.append({
            "itemId": f"gstamp:{gs.get('label', i)}",
            "kind": "graphic_stamp",
            "label": str(gs.get("label", f"Graphic stamp {i + 1}"))[:120],
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "transferable" if has_asset else "unsupported",
            "reason": "graphic_palette_definition" if has_asset else "missing_graphic_asset",
            "payload": {"stamp": gs, "asset": graphic_assets.get(aid)},
        })

    # 7. Footing exceptions (`FootingException[]`) — RF-1: ANY `disposition` is refused!
    for i, exc in enumerate(sess.get("footingExceptions") or []):
        has_disp = exc.get("disposition") is not None
        is_detached = exc.get("removedPage") is not None
        b_idx = page_id_to_idx.get(str(exc.get("page", "")))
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
        items.append({
            "itemId": f"exc:{exc.get('id', i)}",
            "kind": "footing_exception",
            "status": status_label,
            "label": str(exc.get("detail") or f"Footing exception {exc.get('id', i)}")[:120],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "classification": cls,
            "reason": reason,
            "payload": exc,
        })

    # 8. Page statuses (`Record<pageId, PageStatus>`) — RF-3: ALWAYS refused_policy!
    for pid, st_obj in (sess.get("statuses") or {}).items():
        b_idx = page_id_to_idx.get(str(pid))
        st_id = str((st_obj or {}).get("status", "status"))
        items.append({
            "itemId": f"status:{pid}",
            "kind": "page_status",
            "label": f"Page status '{st_id}' on p.{(b_idx or 0) + 1}",
            "beforePage": b_idx,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "page_status_never_transfers_automatically",
            "payload": st_obj,
        })

    # 9. Section sign-offs (`SectionSignoff[]`) — RF-3: ALWAYS refused_policy!
    for i, so in enumerate(sess.get("sectionSignoffs") or []):
        items.append({
            "itemId": f"signoff:{so.get('id', i)}",
            "kind": "section_signoff",
            "label": str(so.get("title") or f"Section sign-off {so.get('initials', '')}")[:120],
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "section_signoff_never_transfers_automatically",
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
    )

    return {
        "previewId": preview_id,
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "changedBeforePages": sorted(changed_pages),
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
            _m, _c, eff, rot, _uu, disp = _page_geometry(pdf.pages[idx].obj)
            page_sizes.append((float(disp[0]), float(disp[1])))

    # RF-5: Strictly validate EVERY selected item BEFORE writing anything!
    by_id = {str(it["itemId"]): it for it in items_list}
    selected_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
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
        if kind != "graphic_stamp":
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

    # Carry graphicAssets from prior binder when graphic marks/stamps are selected.
    prior_graphic_assets: dict[str, Any] = {}
    if prior_binder_path is not None and any(
        it["kind"] == "graphic_stamp" or (it["kind"] == "mark" and (it.get("payload") or {}).get("kind") == "graphic")
        for it in selected_items
    ):
        prior_sess = _load_prior_session(prior_binder_path, None)
        prior_graphic_assets = dict(prior_sess.get("graphicAssets") or {})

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

    def _prov_fields() -> dict[str, Any]:
        return {"by": "agent", "run": run_id} if actor_kind == "agent" else {}

    seq = 1

    def _next_id(prefix: str) -> str:
        nonlocal seq
        val = f"{prefix}_{seq}"
        seq += 1
        return val

    new_bookmarks: list[dict[str, Any]] = []
    export_bookmarks: list[dict[str, Any]] = []
    new_marks: list[dict[str, Any]] = []
    new_links: list[dict[str, Any]] = []
    export_links: list[dict[str, Any]] = []
    new_tapes: list[dict[str, Any]] = []
    new_shapes: list[dict[str, Any]] = []
    new_graphic_stamps: list[dict[str, Any]] = []
    new_graphic_assets: dict[str, Any] = {}
    new_exceptions: list[dict[str, Any]] = []
    new_annotations: list[dict[str, Any]] = []

    carried_mark_ids: dict[str, str] = {}
    carried_tape_ids: dict[str, str] = {}

    # Pass 1: bookmarks, marks, tapes, shapes, graphic stamps, links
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

        pg_id = f"rf_p_{int(item['afterPage'])}"
        if kind == "bookmark":
            bm_id = _next_id("bm")
            bm_obj: dict[str, Any] = {
                "id": bm_id,
                "page": pg_id,
                "title": str(payload.get("title", item["label"])),
                "depth": int(payload.get("depth", 0)),
                **_prov_fields(),
            }
            if payload.get("section") is True:
                bm_obj["section"] = True
            new_bookmarks.append(bm_obj)
            export_bookmarks.append({"title": bm_obj["title"], "page": pg_id, "children": []})
        elif kind == "mark":
            old_id = str(payload.get("id", ""))
            mk_id = _next_id("mk")
            if old_id:
                carried_mark_ids[old_id] = mk_id
            pt = item["afterPoint"]
            nx, ny = float(pt[0]), float(pt[1])
            mk_kind = str(payload.get("kind", "tick"))
            sz = float(payload.get("size", 24))
            sz = max(10.0, min(72.0, sz))
            mk_obj: dict[str, Any] = {
                "id": mk_id,
                "page": pg_id,
                "kind": mk_kind,
                "nx": nx,
                "ny": ny,
                "size": sz,
                "author": str(payload.get("author", "")),
                "created": str(payload.get("created") or now_iso),
                **_prov_fields(),
            }
            for opt_key in ("text", "date", "note", "meaning", "assetId"):
                if payload.get(opt_key) is not None:
                    mk_obj[opt_key] = payload[opt_key]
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
                **_prov_fields(),
            }
            if payload.get("label") is not None:
                lk_obj["label"] = str(payload["label"])
            new_links.append(lk_obj)
            export_links.append({
                "page": pg_id,
                "target_page": tgt_id,
                "rect_n": rect,
            })
        elif kind == "tape":
            old_id = str(payload.get("id", ""))
            tp_id = _next_id("tp")
            if old_id:
                carried_tape_ids[old_id] = tp_id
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
                # Drop stale source references tied to the prior PDF bytes.
                clean_entries.append(ce)
            tp_obj: dict[str, Any] = {
                "id": tp_id,
                "page": pg_id,
                "nx": nx,
                "ny": ny,
                "entries": clean_entries,
                "created": str(payload.get("created") or now_iso),
                **_prov_fields(),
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
                    # Drop stale statedSource tied to prior PDF bytes.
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
            sh_width = float(payload.get("width", 1.5))
            sh_width = max(0.5, min(8.0, sh_width))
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
                **_prov_fields(),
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

    # Pass 2: open footing exceptions ONLY — strict footingExceptionSchema compliance (RF-1 & RF-2).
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
        # Strictly only allowed keys from footingExceptionSchema.strict()!
        # NEVER include origin, status, disposition, or proposals.
        exc_obj: dict[str, Any] = {
            "id": exc_id,
            "page": pg_id,
            "detail": str(payload.get("detail") or item["label"]).strip() or "Open footing exception",
            "created": str(payload.get("created") or now_iso),
            "actor": "agent" if actor_kind == "agent" else "human",
            "followUps": [],
        }
        if actor_kind == "agent":
            exc_obj["run"] = run_id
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
        "preservedOpenExceptions": len(new_exceptions),
        "agentRun": run_id,
        "reopenVerified": True,
    }
