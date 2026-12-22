"""Sparse, anchor-bounded, ambiguity-safe page alignment engine (Stage 3)."""

from __future__ import annotations

from collections import Counter, defaultdict
import time
from typing import Any

from .descriptors import PageDescriptor

_MAX_POSTINGS_PER_KEY = 32
_MAX_CANDIDATES_PER_PAGE = 16


def _hamming_hex(a_hex: str, b_hex: str) -> int:
    try:
        return (int(a_hex, 16) ^ int(b_hex, 16)).bit_count()
    except (TypeError, ValueError):
        return max(len(a_hex), len(b_hex), 16) * 4


def _vhash_bands(sig: str) -> list[str]:
    if not sig:
        return []
    step = max(1, len(sig) // 4)
    return [f"{i}:{sig[i*step:(i+1)*step]}" for i in range(4)]


def _simhash_buckets(sig: str) -> list[str]:
    if len(sig) != 16:
        return []
    return [f"{i}:{sig[i*4:(i+1)*4]}" for i in range(4)]


def _content_identity_key(d: PageDescriptor) -> tuple[Any, ...]:
    # Ignore rotation for matching rotated scans; prefer exact image stream hash
    # when available, else fall back to visual hash + spatial ink zones.
    if d.isBlank:
        return ("blank", "blank", True)
    if d.isScanLike:
        if d.imageStreamSha256:
            return ("scan_img", d.imageStreamSha256, False)
        if d.visualHashesByQuarter:
            best_v = min(d.visualHashesByQuarter.values())
            return ("scan", best_v, tuple(d.spatialZones), False)
    return ("native", d.textSha256, False)


def _best_rotation_distance(b: PageDescriptor, a: PageDescriptor) -> tuple[int, int, int]:
    """Return (min_hamming_dist, rotation_delta_deg, max_bits) across all 4 quarter turns."""
    if not b.visualHashesByQuarter or not a.visualHashesByQuarter:
        return 64, 0, 64
    b_zero = b.visualHashesByQuarter.get("0", "")
    max_bits = max(1, len(b_zero) * 4)
    best_dist = max_bits
    best_rot = 0
    for q_str, a_hash in a.visualHashesByQuarter.items():
        if not b_zero or not a_hash:
            continue
        dist = _hamming_hex(b_zero, a_hash)
        if dist < best_dist:
            best_dist = dist
            best_rot = (int(q_str) + a.rotate - b.rotate) % 360
    return best_dist, best_rot, max_bits


def _score_pair(b: PageDescriptor, a: PageDescriptor) -> tuple[float, list[str], int]:
    """Compute similarity score in [0, 1] with human-readable reasons & rotation delta."""
    reasons: list[str] = []
    v_dist, rot_delta, max_bits = _best_rotation_distance(b, a)

    if b.isBlank and a.isBlank:
        return 1.0, ["both_blank"], 0
    if b.isBlank != a.isBlank:
        return 0.0, ["blank_mismatch"], 0

    if b.hasNativeText and a.hasNativeText and b.textSha256 == a.textSha256:
        score = 1.0
        reasons.append("exact_text_match")
        if b.rotate != a.rotate:
            reasons.append(f"rotation_changed_{b.rotate}_to_{a.rotate}")
        if b.effectiveCropBox != a.effectiveCropBox:
            reasons.append("crop_changed")
        return score, reasons, (a.rotate - b.rotate) % 360

    if b.isScanLike and a.isScanLike:
        if b.imageStreamSha256 and b.imageStreamSha256 == a.imageStreamSha256:
            reasons.append("exact_scan_image_stream_match")
            if b.rotate != a.rotate:
                reasons.append(f"rotation_changed_{b.rotate}_to_{a.rotate}")
            return 1.0, reasons, (a.rotate - b.rotate) % 360
        vis_sim = max(0.0, 1.0 - (v_dist / max_bits))
        if v_dist <= max_bits * 0.10:
            reasons.append("visual_dhash_strong_match")
            if v_dist > 0 or b.rotate != a.rotate:
                reasons.append(f"rotation_delta_{rot_delta}")
        elif v_dist <= max_bits * 0.20:
            reasons.append("visual_dhash_partial_match")
        return round(vis_sim, 4), reasons, rot_delta

    # Token + shingle + heading overlap (excluding doc-wide repeated headers/footers)
    hf_b = {t.lower() for line in b.headerFooterLines for t in line.split()}
    hf_a = {t.lower() for line in a.headerFooterLines for t in line.split()}
    tb = set(b.topTokens) - hf_b
    ta = set(a.topTokens) - hf_a
    tok_union = tb | ta
    tok_jacc = (len(tb & ta) / len(tok_union)) if tok_union else 0.0

    sb = set(b.shingles)
    sa = set(a.shingles)
    sh_union = sb | sa
    sh_jacc = (len(sb & sa) / len(sh_union)) if sh_union else 0.0

    hb = set(b.headingAnchors[:1])
    ha = set(a.headingAnchors[:1])
    head_bonus = 0.15 if (hb and hb == ha) else 0.0
    if head_bonus:
        reasons.append("heading_anchor_match")

    vis_sim = max(0.0, 1.0 - (v_dist / max_bits)) if (b.visualHashesByQuarter and a.visualHashesByQuarter) else 0.0
    if tok_jacc >= 0.7:
        reasons.append("high_token_overlap")
    elif tok_jacc >= 0.35:
        reasons.append("moderate_token_overlap")
    if sh_jacc >= 0.4:
        reasons.append("shingle_overlap")
    if v_dist <= max_bits * 0.125 and vis_sim > 0.85:
        reasons.append("visual_similarity")

    if b.hasNativeText and a.hasNativeText:
        score = min(1.0, 0.50 * tok_jacc + 0.30 * sh_jacc + head_bonus + 0.10 * vis_sim)
        # PDFium renders pages already rotated by /Rotate, so for native PDFs
        # whose text matches, the true coordinate rotation delta is (a.rotate - b.rotate).
        native_rot_delta = (a.rotate - b.rotate) % 360
        return round(score, 4), reasons, native_rot_delta
    else:
        # Mixed native vs scan fallback (discounted so blank white pages do not outscore real native matches)
        score = min(1.0, 0.55 * vis_sim + 0.25 * tok_jacc)
        reasons.append("mixed_mode_comparison")
    return round(score, 4), reasons, rot_delta


def _detect_split_merge_groups(
    unmatched_before: list[PageDescriptor],
    unmatched_after: list[PageDescriptor],
) -> tuple[list[dict[str, Any]], set[int], set[int]]:
    """Detect explicit 1:N split and N:1 merge groups on remaining unmatched pages."""
    groups: list[dict[str, Any]] = []
    used_b: set[int] = set()
    used_a: set[int] = set()

    # 1:N splits (one before -> 2..4 adjacent after pages)
    a_sorted = sorted(unmatched_after, key=lambda d: d.pageIndex)
    for b in unmatched_before:
        if not b.topTokens:
            continue
        tb = set(b.topTokens)
        for i in range(len(a_sorted)):
            if a_sorted[i].pageIndex in used_a:
                continue
            window: list[PageDescriptor] = []
            for j in range(i, min(len(a_sorted), i + 4)):
                cand = a_sorted[j]
                if cand.pageIndex in used_a:
                    break
                if window and cand.pageIndex != window[-1].pageIndex + 1:
                    break
                if not cand.topTokens:
                    break
                window.append(cand)
                if len(window) >= 2:
                    union_a = set().union(*(set(w.topTokens) for w in window))
                    cover = len(tb & union_a) / len(tb)
                    per_child = [len(tb & set(w.topTokens)) / len(tb) for w in window]
                    if cover >= 0.72 and all(c >= 0.18 for c in per_child):
                        groups.append({
                            "kind": "split",
                            "status": "proposed_group",
                            "needsReview": True,
                            "beforePages": [b.pageIndex],
                            "afterPages": [w.pageIndex for w in window],
                            "score": round(cover, 4),
                            "explanation": f"Split candidate: before p.{b.pageNumber} covered {round(cover * 100)}% by after pp.{[w.pageNumber for w in window]}",
                        })
                        used_b.add(b.pageIndex)
                        used_a.update(w.pageIndex for w in window)
                        break
            if b.pageIndex in used_b:
                break

    # N:1 merges (2..4 adjacent before pages -> one after page)
    b_sorted = sorted([d for d in unmatched_before if d.pageIndex not in used_b], key=lambda d: d.pageIndex)
    for a in [d for d in unmatched_after if d.pageIndex not in used_a]:
        if not a.topTokens:
            continue
        ta = set(a.topTokens)
        for i in range(len(b_sorted)):
            if b_sorted[i].pageIndex in used_b:
                continue
            window = []
            for j in range(i, min(len(b_sorted), i + 4)):
                cand = b_sorted[j]
                if cand.pageIndex in used_b:
                    break
                if window and cand.pageIndex != window[-1].pageIndex + 1:
                    break
                if not cand.topTokens:
                    break
                window.append(cand)
                if len(window) >= 2:
                    union_b = set().union(*(set(w.topTokens) for w in window))
                    cover = len(ta & union_b) / len(ta)
                    per_parent = [len(ta & set(w.topTokens)) / len(ta) for w in window]
                    if cover >= 0.72 and all(c >= 0.18 for c in per_parent):
                        groups.append({
                            "kind": "merge",
                            "status": "proposed_group",
                            "needsReview": True,
                            "beforePages": [w.pageIndex for w in window],
                            "afterPages": [a.pageIndex],
                            "score": round(cover, 4),
                            "explanation": f"Merge candidate: before pp.{[w.pageNumber for w in window]} covered {round(cover * 100)}% of after p.{a.pageNumber}",
                        })
                        used_a.add(a.pageIndex)
                        used_b.update(w.pageIndex for w in window)
                        break
            if a.pageIndex in used_a:
                break

    return groups, used_b, used_a


def align_documents(
    before_index: dict[str, Any],
    after_index: dict[str, Any],
    *,
    overrides: dict[str, Any] | None = None,
    min_match_score: float = 0.42,
) -> dict[str, Any]:
    """Align two indexed PDFs using sparse inverted/LSH/visual indices with ambiguity refusal."""
    t0 = time.perf_counter()
    before_pages = [PageDescriptor.from_dict(d) for d in before_index["descriptors"]]
    after_pages = [PageDescriptor.from_dict(d) for d in after_index["descriptors"]]
    ovr = overrides or {}
    pins: list[tuple[int, int]] = [(int(b), int(a)) for b, a in ovr.get("pins", [])]
    excluded_b: set[int] = {int(x) for x in ovr.get("exclusions", {}).get("before", [])}
    excluded_a: set[int] = {int(x) for x in ovr.get("exclusions", {}).get("after", [])}
    unpaired_pairs: set[tuple[int, int]] = {(int(b), int(a)) for b, a in ovr.get("unpaired", [])}
    accepted_pairs: set[tuple[int, int]] = {(int(b), int(a)) for b, a in ovr.get("accepted", [])}
    rejected_pairs: set[tuple[int, int]] = {(int(b), int(a)) for b, a in ovr.get("rejected", [])}

    mappings: list[dict[str, Any]] = []
    matched_b: set[int] = set(excluded_b)
    matched_a: set[int] = set(excluded_a)
    candidate_count = 0

    # 1. Apply explicit reviewer pins first (pins survive recomputation!)
    for b_idx, a_idx in pins:
        if 0 <= b_idx < len(before_pages) and 0 <= a_idx < len(after_pages):
            if b_idx in matched_b or a_idx in matched_a:
                continue
            b_d, a_d = before_pages[b_idx], after_pages[a_idx]
            score, reasons, rot_delta = _score_pair(b_d, a_d)
            mappings.append({
                "beforePage": b_idx,
                "afterPage": a_idx,
                "beforeLabel": b_d.pageLabel,
                "afterLabel": a_d.pageLabel,
                "kind": "pinned",
                "status": "accepted",
                "score": score,
                "confidence": "high",
                "rotationDelta": rot_delta,
                "needsReview": False,
                "source": "human_pin",
                "explanation": "Manually pinned by reviewer" + (f" ({', '.join(reasons)})" if reasons else ""),
                "competingCandidates": [],
            })
            matched_b.add(b_idx)
            matched_a.add(a_idx)

    # 2. Identify duplicate/repeated signatures among remaining unpinned pages -> keep ambiguous!
    rem_b = [d for d in before_pages if d.pageIndex not in matched_b]
    rem_a = [d for d in after_pages if d.pageIndex not in matched_a]
    b_by_sig: dict[tuple[Any, ...], list[PageDescriptor]] = defaultdict(list)
    a_by_sig: dict[tuple[Any, ...], list[PageDescriptor]] = defaultdict(list)
    for d in rem_b:
        b_by_sig[_content_identity_key(d)].append(d)
    for d in rem_a:
        a_by_sig[_content_identity_key(d)].append(d)

    ambiguous_b: set[int] = set()
    ambiguous_a: set[int] = set()
    for key, b_group in b_by_sig.items():
        a_group = a_by_sig.get(key, [])
        if len(b_group) > 1 or len(a_group) > 1:
            if a_group:
                # Duplicate content exists on BOTH sides -> refuse to guess!
                for bd in b_group:
                    ambiguous_b.add(bd.pageIndex)
                for ad in a_group:
                    ambiguous_a.add(ad.pageIndex)

    # 3. Build sparse indices over non-ambiguous remaining after-pages
    text_sha_idx: dict[str, list[int]] = defaultdict(list)
    img_sha_idx: dict[str, list[int]] = defaultdict(list)
    token_idx: dict[str, list[int]] = defaultdict(list)
    shingle_idx: dict[str, list[int]] = defaultdict(list)
    simhash_idx: dict[str, list[int]] = defaultdict(list)
    vhash_idx: dict[str, list[int]] = defaultdict(list)
    token_df: Counter[str] = Counter()
    for ad in rem_a:
        if ad.pageIndex in ambiguous_a:
            continue
        if ad.hasNativeText:
            text_sha_idx[ad.textSha256].append(ad.pageIndex)
            for tok in set(ad.topTokens[:24]):
                token_df[tok] += 1
        if ad.imageStreamSha256:
            img_sha_idx[ad.imageStreamSha256].append(ad.pageIndex)
        for sh in ad.shingles[:16]:
            if len(shingle_idx[sh]) < _MAX_POSTINGS_PER_KEY:
                shingle_idx[sh].append(ad.pageIndex)
        for bk in _simhash_buckets(ad.simhash64):
            if len(simhash_idx[bk]) < _MAX_POSTINGS_PER_KEY:
                simhash_idx[bk].append(ad.pageIndex)
        for vh in set(ad.visualHashesByQuarter.values()):
            if len(vhash_idx[vh]) < _MAX_POSTINGS_PER_KEY:
                vhash_idx[vh].append(ad.pageIndex)
            for bk in _vhash_bands(vh):
                if len(vhash_idx[bk]) < _MAX_POSTINGS_PER_KEY:
                    vhash_idx[bk].append(ad.pageIndex)

    for ad in rem_a:
        if ad.pageIndex in ambiguous_a or not ad.hasNativeText:
            continue
        # Only index informative tokens (avoid ultra-common words)
        for tok in set(ad.topTokens[:24]):
            if token_df[tok] <= max(8, len(after_pages) // 20) and len(token_idx[tok]) < _MAX_POSTINGS_PER_KEY:
                token_idx[tok].append(ad.pageIndex)

    # 4. Generate sparse scored candidate edges
    scored_edges: list[tuple[float, int, int, list[str], int]] = []
    candidates_by_b: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for bd in rem_b:
        if bd.pageIndex in ambiguous_b:
            continue
        cands: set[int] = set()
        if bd.hasNativeText and bd.textSha256 in text_sha_idx:
            cands.update(text_sha_idx[bd.textSha256][:_MAX_CANDIDATES_PER_PAGE])
        if bd.imageStreamSha256 and bd.imageStreamSha256 in img_sha_idx:
            cands.update(img_sha_idx[bd.imageStreamSha256][:_MAX_CANDIDATES_PER_PAGE])
        if bd.isScanLike and bd.visualHashesByQuarter:
            for vh in set(bd.visualHashesByQuarter.values()):
                cands.update(vhash_idx.get(vh, [])[:_MAX_CANDIDATES_PER_PAGE])
                for bk in _vhash_bands(vh):
                    cands.update(vhash_idx.get(bk, [])[:_MAX_CANDIDATES_PER_PAGE])
        if len(cands) < _MAX_CANDIDATES_PER_PAGE:
            # Inverted token & shingle lookups
            hits: Counter[int] = Counter()
            for tok in bd.topTokens[:16]:
                for ai in token_idx.get(tok, ()):
                    hits[ai] += 2
            for sh in bd.shingles[:12]:
                for ai in shingle_idx.get(sh, ()):
                    hits[ai] += 3
            for bk in _simhash_buckets(bd.simhash64):
                for ai in simhash_idx.get(bk, ()):
                    hits[ai] += 1
            for ai, _ in hits.most_common(_MAX_CANDIDATES_PER_PAGE):
                cands.add(ai)
        # Always include nearby physical index window as cheap fallback
        for delta in (-1, 0, 1):
            ai = bd.pageIndex + delta
            if 0 <= ai < len(after_pages) and ai not in matched_a and ai not in ambiguous_a:
                cands.add(ai)

        b_scored: list[tuple[float, int, list[str], int]] = []
        for ai in sorted(cands):
            if ai in matched_a or ai in ambiguous_a:
                continue
            if (bd.pageIndex, ai) in unpaired_pairs or (bd.pageIndex, ai) in rejected_pairs:
                continue
            candidate_count += 1
            ad = after_pages[ai]
            score, reasons, rot_delta = _score_pair(bd, ad)
            if score >= min_match_score:
                b_scored.append((score, ai, reasons, rot_delta))
        b_scored.sort(key=lambda x: (-x[0], abs(x[1] - bd.pageIndex), x[1]))
        for score, ai, reasons, rot_delta in b_scored[:5]:
            candidates_by_b[bd.pageIndex].append({
                "afterPage": ai,
                "afterLabel": after_pages[ai].pageLabel,
                "score": score,
                "reasons": reasons,
            })
        for score, ai, reasons, rot_delta in b_scored[:_MAX_CANDIDATES_PER_PAGE]:
            scored_edges.append((score, bd.pageIndex, ai, reasons, rot_delta))

    # 5. Deterministic greedy best-first assignment (preferring exact/strong matches first)
    scored_edges.sort(key=lambda e: (-e[0], abs(e[2] - e[1]), e[1], e[2]))
    weak_edges: list[tuple[float, int, int, list[str], int]] = []
    for score, bi, ai, reasons, rot_delta in scored_edges:
        if score < 0.70:
            weak_edges.append((score, bi, ai, reasons, rot_delta))
            continue
        if bi in matched_b or ai in matched_a:
            continue
        bd, ad = before_pages[bi], after_pages[ai]
        competing = [c for c in candidates_by_b[bi] if c["afterPage"] != ai and c["afterPage"] not in matched_a][:3]
        ambiguous_margin = bool(competing and competing[0]["score"] >= score - 0.04 and score < 0.99)
        if ambiguous_margin:
            ambiguous_b.add(bi)
            continue

        if bd.hasNativeText and ad.hasNativeText and bd.textSha256 == ad.textSha256:
            kind = "rotated" if rot_delta != 0 else "equal"
        elif bd.isScanLike and ad.isScanLike and score >= 0.9:
            kind = "rotated" if rot_delta != 0 else "equal"
        else:
            kind = "modified" if abs(bi - ai) <= 1 or bi == ai else "moved"

        is_accepted = (bi, ai) in accepted_pairs
        conf = "high" if score >= 0.9 else ("medium" if score >= 0.65 else "low")
        status = "accepted" if is_accepted else ("matched" if conf == "high" else "needs_review")
        mappings.append({
            "beforePage": bi,
            "afterPage": ai,
            "beforeLabel": bd.pageLabel,
            "afterLabel": ad.pageLabel,
            "kind": kind,
            "status": status,
            "score": score,
            "confidence": conf,
            "rotationDelta": rot_delta,
            "moved": bi != ai,
            "needsReview": not is_accepted and conf != "high",
            "source": "human_accepted" if is_accepted else "auto_alignment",
            "explanation": ", ".join(reasons) if reasons else f"Matched with score {score:.2f}",
            "competingCandidates": competing,
        })
        matched_b.add(bi)
        matched_a.add(ai)

    # 6. Detect explicit 1:N split and N:1 merge groups BEFORE falling back to weak 1:1 matches
    rem_unmatched_b = [d for d in before_pages if d.pageIndex not in matched_b and d.pageIndex not in ambiguous_b]
    rem_unmatched_a = [d for d in after_pages if d.pageIndex not in matched_a and d.pageIndex not in ambiguous_a]
    groups, g_used_b, g_used_a = _detect_split_merge_groups(rem_unmatched_b, rem_unmatched_a)
    matched_b.update(g_used_b)
    matched_a.update(g_used_a)

    # 6b. Assign remaining weak 1:1 matches (marked needsReview)
    for score, bi, ai, reasons, rot_delta in weak_edges:
        if bi in matched_b or ai in matched_a or bi in ambiguous_b or ai in ambiguous_a:
            continue
        bd, ad = before_pages[bi], after_pages[ai]
        competing = [c for c in candidates_by_b[bi] if c["afterPage"] != ai and c["afterPage"] not in matched_a][:3]
        if competing and competing[0]["score"] >= score - 0.04:
            ambiguous_b.add(bi)
            continue
        is_accepted = (bi, ai) in accepted_pairs
        conf = "medium" if score >= 0.65 else "low"
        mappings.append({
            "beforePage": bi,
            "afterPage": ai,
            "beforeLabel": bd.pageLabel,
            "afterLabel": ad.pageLabel,
            "kind": "modified" if abs(bi - ai) <= 1 or bi == ai else "moved",
            "status": "accepted" if is_accepted else "needs_review",
            "score": score,
            "confidence": conf,
            "rotationDelta": rot_delta,
            "moved": bi != ai,
            "needsReview": not is_accepted,
            "source": "human_accepted" if is_accepted else "auto_alignment",
            "explanation": ", ".join(reasons) if reasons else f"Matched with score {score:.2f}",
            "competingCandidates": competing,
        })
        matched_b.add(bi)
        matched_a.add(ai)

    # 7. Emit explicit unresolved ambiguous records (never guess!)
    unresolved: list[dict[str, Any]] = []
    for bi in sorted(ambiguous_b):
        bd = before_pages[bi]
        key = _content_identity_key(bd)
        cands = [
            {"afterPage": ad.pageIndex, "afterLabel": ad.pageLabel, "score": 1.0 if ad.isBlank == bd.isBlank else 0.0}
            for ad in a_by_sig.get(key, [])[:5]
        ] or candidates_by_b.get(bi, [])[:5]
        unresolved.append({
            "side": "before",
            "beforePage": bi,
            "beforeLabel": bd.pageLabel,
            "kind": "unresolved",
            "status": "unresolved",
            "reason": "ambiguous_duplicate" if key[0] in ("blank", "scan", "native") and len(a_by_sig.get(key, [])) > 1 else "close_competing_candidates",
            "competingCandidates": cands,
            "explanation": "Multiple identical or near-identical candidate pages found; manual pin required.",
        })
    for ai in sorted(ambiguous_a):
        ad = after_pages[ai]
        key = _content_identity_key(ad)
        cands = [
            {"beforePage": bd.pageIndex, "beforeLabel": bd.pageLabel, "score": 1.0}
            for bd in b_by_sig.get(key, [])[:5]
        ]
        unresolved.append({
            "side": "after",
            "afterPage": ai,
            "afterLabel": ad.pageLabel,
            "kind": "unresolved",
            "status": "unresolved",
            "reason": "ambiguous_duplicate",
            "competingCandidates": cands,
            "explanation": "Duplicate/blank page has multiple possible source counterparts; manual pin required.",
        })

    # 8. Emit removed / added / excluded pages
    removed = [
        {"beforePage": d.pageIndex, "beforeLabel": d.pageLabel, "kind": "excluded" if d.pageIndex in excluded_b else "removed"}
        for d in before_pages
        if (d.pageIndex not in matched_b or d.pageIndex in excluded_b) and d.pageIndex not in ambiguous_b
    ]
    added = [
        {"afterPage": d.pageIndex, "afterLabel": d.pageLabel, "kind": "excluded" if d.pageIndex in excluded_a else "added"}
        for d in after_pages
        if (d.pageIndex not in matched_a or d.pageIndex in excluded_a) and d.pageIndex not in ambiguous_a
    ]

    mappings.sort(key=lambda m: (m["afterPage"], m["beforePage"]))
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "beforeSha256": before_index["sha256"],
        "afterSha256": after_index["sha256"],
        "beforePageCount": len(before_pages),
        "afterPageCount": len(after_pages),
        "candidateCount": candidate_count,
        "alignElapsedMs": elapsed_ms,
        "mappings": mappings,
        "groups": groups,
        "added": added,
        "removed": removed,
        "unresolved": unresolved,
        "summary": {
            "matchedCount": len(mappings),
            "groupCount": len(groups),
            "addedCount": len([a for a in added if a["kind"] == "added"]),
            "removedCount": len([r for r in removed if r["kind"] == "removed"]),
            "unresolvedCount": len(unresolved),
            "needsReviewCount": sum(1 for m in mappings if m["needsReview"]) + len(groups) + len(unresolved),
        },
    }
