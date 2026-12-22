"""Accounting workpaper rollforward preview and execution engine (Stage 8)."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import pikepdf

from .. import binder as binder_mod
from .. import session_store
from ..pdf_snapshot import read_pdf_snapshot
from .descriptors import RevisionInputError

# Items that MUST NEVER transfer automatically as valid/approved on a revised packet.
_REFUSED_POLICY_KINDS = frozenset({
    "reviewed_status", "closed_exception", "waiver", "human_signoff", "signature", "approval",
})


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


def preview_rollforward(
    alignment: dict[str, Any],
    *,
    prior_binder_path: str | Path | None = None,
    prior_session: dict[str, Any] | None = None,
    changed_before_pages: set[int] | None = None,
) -> dict[str, Any]:
    """Inventory and classify every prior workpaper item for rollforward onto revised sources."""
    sess = _load_prior_session(prior_binder_path, prior_session)
    changed_pages = changed_before_pages or set()

    # Map prior page ID -> physical 0-based page index
    pages = sess.get("pages", [])
    page_id_to_idx: dict[str, int] = {}
    for idx, p in enumerate(pages):
        pid = p.get("id")
        if pid:
            page_id_to_idx[str(pid)] = idx

    # Map beforePage -> alignment mapping entry
    by_before: dict[int, dict[str, Any]] = {}
    for m in alignment.get("mappings", []):
        by_before[int(m["beforePage"])] = m
    ambiguous_before = {int(u["beforePage"]) for u in alignment.get("unresolved", []) if u.get("side") == "before"}

    items: list[dict[str, Any]] = []

    def _classify_target(before_idx: int | None, *, force_policy_refuse: str | None = None, has_operand: bool = False) -> tuple[str, str, int | None, int]:
        if force_policy_refuse:
            return "refused_policy", force_policy_refuse, None, 0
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
        if has_operand and before_idx in changed_pages:
            return "uncertain", "linked_operand_page_changed_fresh_corroboration_required", int(m["afterPage"]), rot_delta
        return "transferable", "target_aligned_high_confidence", int(m["afterPage"]), rot_delta

    # 1. Bookmarks
    for i, bm in enumerate(sess.get("bookmarks", [])):
        b_idx = page_id_to_idx.get(str(bm.get("page", "")))
        cls, reason, a_idx, rot = _classify_target(b_idx)
        items.append({
            "itemId": f"bm:{i}",
            "kind": "bookmark",
            "label": str(bm.get("title", f"Bookmark {i + 1}")),
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "classification": cls,
            "reason": reason,
            "payload": bm,
        })

    # 2. Marks (tick marks, annotations, notes, tapes)
    for i, mk in enumerate(sess.get("marks", [])):
        mk_kind = str(mk.get("kind", "mark"))
        b_idx = page_id_to_idx.get(str(mk.get("page", "")))
        is_tape = mk_kind == "tape"
        cls, reason, a_idx, rot = _classify_target(b_idx, has_operand=is_tape)
        nx, ny = float(mk.get("nx", 0.5)), float(mk.get("ny", 0.5))
        new_nx, new_ny = _rotate_normalized_point(nx, ny, rot)
        items.append({
            "itemId": f"mark:{mk.get('id', i)}",
            "kind": mk_kind,
            "label": str(mk.get("text") or mk.get("note") or f"{mk_kind} on page {(b_idx or 0) + 1}")[:80],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": [nx, ny],
            "afterPoint": [new_nx, new_ny] if a_idx is not None else None,
            "classification": cls,
            "reason": reason,
            "payload": mk,
        })

    # 3. Links / connectors
    for i, lnk in enumerate(sess.get("links", [])):
        b_from = page_id_to_idx.get(str(lnk.get("page", "")))
        b_to = page_id_to_idx.get(str(lnk.get("target", "")))
        cls1, r1, a_from, rot1 = _classify_target(b_from)
        cls2, r2, a_to, _ = _classify_target(b_to)
        if cls1 == "transferable" and cls2 == "transferable":
            cls, reason = "transferable", "both_link_endpoints_aligned"
        elif "obsolete" in (cls1, cls2):
            cls, reason = "obsolete", "link_endpoint_removed"
        else:
            cls, reason = "uncertain", f"{r1}; {r2}"
        items.append({
            "itemId": f"link:{i}",
            "kind": "link",
            "label": f"Cross-reference p.{(b_from or 0) + 1} -> p.{(b_to or 0) + 1}",
            "beforePage": b_from,
            "afterPage": a_from,
            "targetAfterPage": a_to,
            "rotationDelta": rot1,
            "classification": cls,
            "reason": reason,
            "payload": lnk,
        })

    # 4. Footing exceptions (open exceptions transfer visibly; closed/waived MUST NOT transfer!)
    for i, exc in enumerate(sess.get("footingExceptions", [])):
        status = str(exc.get("status", "open")).lower()
        b_idx = page_id_to_idx.get(str(exc.get("page", "")))
        if status in ("resolved", "waived", "closed"):
            cls, reason, a_idx, rot = _classify_target(
                b_idx,
                force_policy_refuse="prior_waiver_or_resolution_never_transfers_automatically",
            )
        else:
            cls, reason, a_idx, rot = _classify_target(b_idx)
        items.append({
            "itemId": f"exc:{exc.get('id', i)}",
            "kind": "footing_exception",
            "status": status,
            "label": str(exc.get("detail") or f"Footing exception {exc.get('id', i)}"),
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "classification": cls,
            "reason": reason,
            "payload": exc,
        })

    # 5. Human waivers, section sign-offs, and signatures — ALWAYS refused_policy!
    for i, w in enumerate(sess.get("waivers", [])):
        items.append({
            "itemId": f"waiver:{w.get('id', i)}",
            "kind": "waiver",
            "label": str(w.get("reason") or f"Prior waiver {i + 1}"),
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "human_waiver_cannot_transfer_to_revised_packet",
            "payload": w,
        })
    for i, so in enumerate(sess.get("signoffs", [])):
        items.append({
            "itemId": f"signoff:{so.get('id', i)}",
            "kind": "human_signoff",
            "label": str(so.get("title") or f"Prior sign-off {so.get('initials', '')}"),
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "human_approval_and_review_status_never_transfer_automatically",
            "payload": so,
        })
    for i, sig in enumerate(sess.get("signatures", [])):
        items.append({
            "itemId": f"sig:{i}",
            "kind": "signature",
            "label": str(sig.get("fieldName") or f"Prior signature {i + 1}"),
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "digital_signatures_cannot_carry_over_to_new_bytes",
            "payload": sig,
        })

    counts = {
        "total": len(items),
        "transferable": sum(1 for it in items if it["classification"] == "transferable"),
        "uncertain": sum(1 for it in items if it["classification"] == "uncertain"),
        "obsolete": sum(1 for it in items if it["classification"] == "obsolete"),
        "unsupported": sum(1 for it in items if it["classification"] == "unsupported"),
        "refused_policy": sum(1 for it in items if it["classification"] == "refused_policy"),
    }

    digest_payload = json.dumps({
        "beforeSha": alignment["beforeSha256"],
        "afterSha": alignment["afterSha256"],
        "items": [(it["itemId"], it["classification"], it["afterPage"]) for it in items],
    }, separators=(",", ":"), sort_keys=True).encode("utf-8")
    preview_id = sha256(digest_payload).hexdigest()

    return {
        "previewId": preview_id,
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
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
) -> dict[str, Any]:
    """Create a NEW working binder PDF on revised_after_path with only explicitly selected items."""
    if preview.get("previewId") != expected_preview_id:
        raise RevisionInputError("STALE_PREVIEW", "Rollforward preview changed. Regenerate preview before applying.")
    _, cur_after_sha = read_pdf_snapshot(str(revised_after_path), operation="Rollforward revised source verify")
    if cur_after_sha != expected_after_sha256.lower() or cur_after_sha != preview.get("afterSha256"):
        raise RevisionInputError("SOURCE_CHANGED", "Revised source PDF changed after rollforward preview.")

    dest = Path(output_binder_path).expanduser().resolve()
    if dest == Path(revised_after_path).resolve():
        raise RevisionInputError("OVERWRITE_REFUSED", "Rollforward must write to a separate new working binder PDF.")
    if dest.exists():
        raise RevisionInputError("OUTPUT_EXISTS", "Destination binder already exists; choose a new filename.")

    by_id = {it["itemId"]: it for it in preview.get("items", [])}
    selected_set = set(selected_item_ids)
    for sid in selected_set:
        if sid not in by_id:
            raise RevisionInputError("UNKNOWN_ITEM", f"Selected item '{sid}' is not in this preview.")
        item = by_id[sid]
        if item["classification"] in ("refused_policy", "obsolete", "unsupported"):
            raise RevisionInputError(
                "TRANSFER_REFUSED",
                f"Item '{sid}' ({item['classification']}) cannot be transferred: {item['reason']}",
            )

    # Determine page count of revised_after_path via pikepdf
    import pikepdf
    with pikepdf.open(str(revised_after_path)) as pdf:
        after_count = len(pdf.pages)

    new_pages = [
        {"id": f"rf_p{idx + 1}", "source": "R", "index": idx}
        for idx in range(after_count)
    ]
    new_bookmarks: list[dict[str, Any]] = []
    new_marks: list[dict[str, Any]] = []
    new_annotations: list[dict[str, Any]] = []
    new_links: list[dict[str, Any]] = []
    new_exceptions: list[dict[str, Any]] = []

    for sid in selected_item_ids:
        it = by_id[sid]
        a_idx = it.get("afterPage")
        if a_idx is None or not (0 <= a_idx < after_count):
            continue
        pg_id = new_pages[a_idx]["id"]
        kind = it["kind"]
        payload = it["payload"]
        if kind == "bookmark":
            new_bookmarks.append({"title": payload.get("title", "Section"), "page": pg_id})
        elif kind == "link":
            t_idx = it.get("targetAfterPage")
            if t_idx is not None and 0 <= t_idx < after_count:
                new_links.append({"page": pg_id, "target_page": new_pages[t_idx]["id"], "rect_n": payload.get("rect_n", [0.1, 0.1, 0.2, 0.15])})
        elif kind == "footing_exception":
            new_exceptions.append({
                **payload,
                "page": pg_id,
                "origin": "rollforward",
                "status": "open",  # Always stays visibly open!
            })
        else:
            nx, ny = it.get("afterPoint") or [0.5, 0.5]
            note_text = str(payload.get("note") or payload.get("text") or "")
            new_marks.append({
                **payload,
                "page": pg_id,
                "nx": nx,
                "ny": ny,
                "origin": "rollforward",
                "beforePage": it["beforePage"],
                "needsCorroboration": it["classification"] == "uncertain",
            })
            if kind in ("tick", "note", "text"):
                new_annotations.append({
                    "kind": "tick" if kind == "tick" else "note",
                    "page": pg_id,
                    "nx": nx,
                    "ny": ny,
                    "author": "RF-AG" if actor_kind == "agent" else str(payload.get("author", "RF")),
                    "note": note_text[:200],
                })

    session_obj = {
        "formatVersion": 15,
        "origin": "revision_rollforward",
        "beforeSha256": preview["beforeSha256"],
        "afterSha256": cur_after_sha,
        "previewId": preview["previewId"],
        "pages": new_pages,
        "bookmarks": new_bookmarks,
        "marks": new_marks,
        "links": new_links,
        "footingExceptions": new_exceptions,
        "signoffs": [],   # Never carry human approvals
        "waivers": [],    # Never carry prior waivers
    }
    spec = {
        "sources": {"R": str(Path(revised_after_path).resolve())},
        "pages": new_pages,
        "bookmarks": new_bookmarks,
        "annotations": new_annotations,
        "links": new_links,
        "flatten": False,
        "session": session_obj,
        "output": str(dest),
    }
    binder_mod.export_binder(spec)

    # Verify reopen through the existing binder reader!
    with pikepdf.open(str(dest)) as reopened_pdf:
        reopened = session_store.read_session(reopened_pdf)
    if not reopened or not reopened.get("session"):
        raise RevisionInputError("REOPEN_VERIFY_FAILED", "Exported rollforward binder could not be reopened.")

    return {
        "outputPath": str(dest),
        "outputSha256": read_pdf_snapshot(str(dest), operation="Rollforward output hash")[1],
        "transferredCount": len(selected_item_ids),
        "transferredBookmarks": len(new_bookmarks),
        "transferredMarks": len(new_marks),
        "transferredLinks": len(new_links),
        "preservedOpenExceptions": len(new_exceptions),
        "reopenVerified": True,
    }
