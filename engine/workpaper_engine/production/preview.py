"""Real dry-run engine preview with temp-file execution, per-source provenance, and exact loss inventory (Stage 1 Round 3)."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name

from ..form_calc import AppearanceReadBudget, shown_field_text
from .common import (
    ProductionRefusal,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    production_io_context,
    read_authorized_file_bytes,
    read_snapshot,
    refuse_if_signed,
    require_absolute_path,
    safe_output_dir,
    safe_output_file,
    validate_safe_filename,
)
from .marks_bates import plan_bates_batch_outputs
from .workflows import (
    PREDEFINED_WORKFLOWS,
    _file_fingerprint,
    default_checkpoint_path,
    inspect_job_checkpoint,
    validate_and_load_checkpoint,
)

_SESSION_ATTACHMENT = "workpaper.session.json"
_INFO_KEYS = ("/Title", "/Author", "/Subject", "/Keywords", "/Creator", "/Producer")
_PREVIEW_OWNER_MARKER = ".ledgerpdf-preview-owner.json"
_PREVIEW_DIR_PREFIX = "ledgerpdf-preview-"
_STALE_PREVIEW_SECONDS = 3600.0
_DIR_OUTPUT_OPS = frozenset({
    "production_bates_batch",
    "production_attachments_extract",
    "production_workflow_run",
})
_READ_ONLY_ON_SIGNED_OPS = frozenset({
    "production_attachments_extract",
})


def _windows_pid_alive(pid: int, open_process: Any, close_handle: Any, last_error: Any) -> bool | None:
    """Query-only Windows probe. An exited process whose handle still opens counts as alive (never deletes early)."""
    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        close_handle(handle)
        return True
    code = last_error()
    if code == 87:  # ERROR_INVALID_PARAMETER: no process has this id
        return False
    if code == 5:  # ERROR_ACCESS_DENIED: the process exists
        return True
    return None


def _is_pid_alive(pid: int) -> bool | None:
    """Return True if alive, False ONLY when confirmed absent, None if ambiguous."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) is not a harmless probe on Windows, so ask the kernel instead.
        try:
            import ctypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle.restype = ctypes.c_int
            return _windows_pid_alive(pid, kernel.OpenProcess, kernel.CloseHandle, ctypes.get_last_error)
        except (OSError, AttributeError, ctypes.ArgumentError):
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def cleanup_stale_preview_dirs(*, max_age_seconds: float = _STALE_PREVIEW_SECONDS) -> int:
    """E8/T12: Remove ONLY orphaned LedgerPDF-created preview temp dirs whose owner PID is confirmed gone."""
    root = Path(tempfile.gettempdir())
    removed = 0
    now = time.time()
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.startswith(_PREVIEW_DIR_PREFIX) or entry.is_symlink() or not entry.is_dir():
            continue
        marker = entry / _PREVIEW_OWNER_MARKER
        if not marker.is_file() or marker.is_symlink():
            continue
        try:
            meta = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(meta, dict):
            continue
        pid = int(meta.get("pid", 0) or 0)
        created_at = float(meta.get("createdAt", now) or now)
        if pid == os.getpid():
            continue
        alive = _is_pid_alive(pid)
        if alive is not False:
            continue
        try:
            shutil.rmtree(entry, ignore_errors=False)
            removed += 1
        except OSError:
            continue
    return removed


def _count_outline_items(pdf: pikepdf.Pdf) -> int:
    def _walk(items: Any) -> int:
        total = 0
        for it in items:
            total += 1
            if getattr(it, "children", None):
                total += _walk(list(it.children))
        return total

    try:
        with pdf.open_outline() as ol:
            return _walk(list(ol.root))
    except Exception:
        return 0


def _collect_struct_info(pdf: pikepdf.Pdf) -> tuple[int, list[str], dict[str, int]]:
    """E5/T3: Count structure elements, collect /Alt strings, and count elements per /S role."""
    root = pdf.Root.get("/StructTreeRoot")
    if not isinstance(root, Dictionary):
        return 0, [], {}
    seen: set[tuple[int, int] | int] = set()
    stack: list[Any] = [root.get("/K")]
    count = 0
    alts: list[str] = []
    by_type: dict[str, int] = {}
    while stack and count < 50_000:
        cur = stack.pop()
        if cur is None:
            continue
        if isinstance(cur, Array):
            stack.extend(list(cur))
            continue
        if isinstance(cur, Dictionary):
            key = cur.objgen if cur.objgen != (0, 0) else id(cur)
            if key in seen:
                continue
            seen.add(key)
            if "/S" in cur:
                count += 1
                role = str(cur.get("/S", "")).lstrip("/") or "Unknown"
                by_type[role] = by_type.get(role, 0) + 1
            alt_val = cur.get("/Alt")
            if alt_val is not None:
                alt_str = str(alt_val).strip()
                if alt_str:
                    alts.append(alt_str)
            if "/K" in cur:
                stack.append(cur.get("/K"))
    return count, sorted(alts), dict(sorted(by_type.items()))


def _collect_form_info(pdf: pikepdf.Pdf) -> tuple[bool, dict[str, str], dict[str, str], int, list[dict[str, Any]]]:
    """E2/T2: Recursively inspect /AcroForm /Fields with dotted names, per-entry source/page, plus widget count."""
    has_acro = isinstance(pdf.Root.get("/AcroForm"), Dictionary)
    all_fields: dict[str, str] = {}
    values: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    widgets = 0
    visited: set[tuple[int, int] | int] = set()
    appearance_budget = AppearanceReadBudget()

    page_obj_to_num: dict[tuple[int, int], int] = {}
    for p_idx, pg in enumerate(pdf.pages, start=1):
        if pg.obj.objgen != (0, 0):
            page_obj_to_num[pg.obj.objgen] = p_idx

    def _widget_page(node: Dictionary) -> int | None:
        p_ref = node.get("/P")
        if isinstance(p_ref, Dictionary) and p_ref.objgen in page_obj_to_num:
            return page_obj_to_num[p_ref.objgen]
        return None

    def _walk_field(node: Any, prefix: str, depth: int) -> None:
        if depth > 48 or not isinstance(node, Dictionary):
            return
        key = node.objgen if node.objgen != (0, 0) else id(node)
        if key in visited:
            return
        visited.add(key)
        t = str(node.get("/T", "")) if "/T" in node else ""
        full_name = f"{prefix}.{t}" if (prefix and t) else (t or prefix)
        kids = node.get("/Kids")
        if isinstance(kids, Array) and len(kids) > 0:
            has_named_kid = any(isinstance(k, Dictionary) and "/T" in k for k in kids)
            if has_named_kid:
                for k in kids:
                    _walk_field(k, full_name, depth + 1)
                return
        v = node.get("/V")
        sv = shown_field_text(node, v, appearance_budget).strip() if v is not None else ""
        pg_num = _widget_page(node)
        if pg_num is None and isinstance(kids, Array):
            for k in kids:
                if isinstance(k, Dictionary):
                    pg_num = _widget_page(k)
                    if pg_num is not None:
                        break
        raw_name = full_name or f"field_{len(all_fields) + 1}"
        fname = raw_name
        if fname in all_fields:
            idx = 2
            while f"{fname}#{idx}" in all_fields:
                idx += 1
            fname = f"{fname}#{idx}"
        all_fields[fname] = sv
        if sv:
            values[fname] = sv
            entries.append({"name": raw_name, "value": sv, "page": pg_num})

    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary) and isinstance(acro.get("/Fields"), Array):
        for f in acro.get("/Fields"):
            _walk_field(f, "", 0)

    for p_idx, page in enumerate(pdf.pages, start=1):
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
                    widgets += 1
                    if not has_acro:
                        t = str(a.get("/T", "")) if "/T" in a else ""
                        v = a.get("/V")
                        if v is not None and str(v).strip() and t:
                            sv = shown_field_text(a, v, appearance_budget).strip()
                            if t not in values:
                                values[t] = sv
                            entries.append({"name": t, "value": sv, "page": p_idx})
    return has_acro, all_fields, values, widgets, entries


def inventory_pdf_bytes(data: bytes) -> dict[str, Any]:
    """Compute a complete structural inventory of PDF bytes for real before/after loss diffs."""
    texts = extract_all_text(data)
    page_text_chars = [len("".join(t.split())) for t in texts]
    text_chars = sum(page_text_chars)
    text_pages = sum(1 for t in texts if t.strip())
    annots_by_type: dict[str, int] = {}
    page_annots: list[dict[str, int]] = []
    page_links: list[int] = []
    page_widgets: list[int] = []
    links_count = 0

    with open_pdf_bytes(data) as pdf:
        page_count = len(pdf.pages)
        for pg in pdf.pages:
            p_ann: dict[str, int] = {}
            p_links = 0
            p_widgets = 0
            annots = pg.obj.get("/Annots")
            if isinstance(annots, Array):
                for a in annots:
                    if not isinstance(a, Dictionary):
                        continue
                    sub = str(a.get("/Subtype", "/Unknown")).lstrip("/") or "Unknown"
                    annots_by_type[sub] = annots_by_type.get(sub, 0) + 1
                    p_ann[sub] = p_ann.get(sub, 0) + 1
                    if sub == "Link":
                        links_count += 1
                        p_links += 1
                    elif sub == "Widget":
                        p_widgets += 1
            page_annots.append(dict(sorted(p_ann.items())))
            page_links.append(p_links)
            page_widgets.append(p_widgets)
        has_acro, acro_fields, form_values, widget_count, form_entries = _collect_form_info(pdf)
        bookmarks_count = _count_outline_items(pdf)
        attachments = sorted(str(n) for n in pdf.attachments.keys() if str(n) != _SESSION_ATTACHMENT)
        has_page_labels = "/PageLabels" in pdf.Root
        has_tags = "/StructTreeRoot" in pdf.Root
        tag_count, alt_texts, tag_counts_by_type = _collect_struct_info(pdf) if has_tags else (0, [], {})
        doc_lang = str(pdf.Root.get("/Lang", "")).strip() if pdf.Root.get("/Lang") is not None else ""
        doc_props: dict[str, str] = {}
        info = pdf.trailer.get("/Info")
        if isinstance(info, Dictionary):
            for k in _INFO_KEYS:
                if k in info and info.get(k) is not None:
                    val = str(info.get(k)).strip()
                    if val:
                        doc_props[k.lstrip("/")] = val
        has_xmp = "/Metadata" in pdf.Root
        has_session = has_embedded_session(pdf)

    return {
        "pageCount": page_count,
        "searchableTextChars": text_chars,
        "searchableTextPages": text_pages,
        "pageTextChars": page_text_chars,
        "annotationsByType": dict(sorted(annots_by_type.items())),
        "pageAnnotsByType": page_annots,
        "pageLinksCount": page_links,
        "pageWidgetCount": page_widgets,
        "hasAcroForm": has_acro,
        "acroFormFields": dict(sorted(acro_fields.items())),
        "acroFormFieldCount": len(acro_fields),
        "formValues": dict(sorted(form_values.items())),
        "formFieldEntries": form_entries,
        "formWidgetCount": widget_count,
        "linksCount": links_count,
        "bookmarksCount": bookmarks_count,
        "attachments": attachments,
        "hasPageLabels": has_page_labels,
        "hasTags": has_tags,
        "tagElementCount": tag_count,
        "tagCountsByType": tag_counts_by_type,
        "language": doc_lang,
        "altTexts": alt_texts,
        "documentProperties": dict(sorted(doc_props.items())),
        "hasXmpMetadata": has_xmp,
        "hasSession": has_session,
    }


def _slice_inventory(inv: dict[str, Any], page_indices: list[int]) -> dict[str, Any]:
    """E3/E4: Slice a multi-page inventory down to one source document's exact output pages."""
    valid = [i for i in page_indices if 0 <= i < inv["pageCount"]]
    p_texts = inv.get("pageTextChars") or []
    p_annots = inv.get("pageAnnotsByType") or []
    p_links = inv.get("pageLinksCount") or []
    p_widgets = inv.get("pageWidgetCount") or []

    annots: dict[str, int] = {}
    for i in valid:
        if i < len(p_annots):
            for k, v in p_annots[i].items():
                annots[k] = annots.get(k, 0) + int(v)
    return {
        **inv,
        "pageCount": len(valid),
        "searchableTextChars": sum(p_texts[i] for i in valid if i < len(p_texts)),
        "searchableTextPages": sum(1 for i in valid if i < len(p_texts) and p_texts[i] > 0),
        "annotationsByType": dict(sorted(annots.items())),
        "linksCount": sum(p_links[i] for i in valid if i < len(p_links)),
        "formWidgetCount": sum(p_widgets[i] for i in valid if i < len(p_widgets)),
    }


def aggregate_inventories(inventories: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum/merge multiple PDF inventories for display summaries."""
    if not inventories:
        return {
            "pageCount": 0,
            "searchableTextChars": 0,
            "searchableTextPages": 0,
            "pageTextChars": [],
            "annotationsByType": {},
            "pageAnnotsByType": [],
            "pageLinksCount": [],
            "pageWidgetCount": [],
            "hasAcroForm": False,
            "acroFormFields": {},
            "acroFormFieldCount": 0,
            "formValues": {},
            "formFieldEntries": [],
            "formWidgetCount": 0,
            "linksCount": 0,
            "bookmarksCount": 0,
            "attachments": [],
            "hasPageLabels": False,
            "hasTags": False,
            "tagElementCount": 0,
            "tagCountsByType": {},
            "language": "",
            "altTexts": [],
            "documentProperties": {},
            "hasXmpMetadata": False,
            "hasSession": False,
        }
    if len(inventories) == 1:
        return inventories[0]
    annots: dict[str, int] = {}
    acro_fields: dict[str, str] = {}
    forms: dict[str, str] = {}
    form_entries: list[dict[str, Any]] = []
    tag_by_type: dict[str, int] = {}
    langs: list[str] = []
    atts: set[str] = set()
    props: dict[str, str] = {}
    alts: list[str] = []
    for idx, inv in enumerate(inventories):
        for k, v in inv["annotationsByType"].items():
            annots[k] = annots.get(k, 0) + int(v)
        for k, v in (inv.get("acroFormFields") or {}).items():
            fkey = k if k not in acro_fields else f"{k}#{idx + 1}"
            acro_fields[fkey] = v
        for k, v in inv["formValues"].items():
            fkey = k if k not in forms else f"{k}#{idx + 1}"
            forms[fkey] = v
        for fe in (inv.get("formFieldEntries") or []):
            form_entries.append({**fe, "source": idx + 1})
        for role, rcnt in (inv.get("tagCountsByType") or {}).items():
            tag_by_type[role] = tag_by_type.get(role, 0) + int(rcnt)
        if inv.get("language") and inv["language"] not in langs:
            langs.append(str(inv["language"]))
        atts.update(inv["attachments"])
        alts.extend(inv.get("altTexts") or [])
        for k, v in inv["documentProperties"].items():
            if k not in props:
                props[k] = v
    return {
        "pageCount": sum(i["pageCount"] for i in inventories),
        "searchableTextChars": sum(i["searchableTextChars"] for i in inventories),
        "searchableTextPages": sum(i["searchableTextPages"] for i in inventories),
        "pageTextChars": [c for i in inventories for c in (i.get("pageTextChars") or [])],
        "annotationsByType": dict(sorted(annots.items())),
        "pageAnnotsByType": [a for i in inventories for a in (i.get("pageAnnotsByType") or [])],
        "pageLinksCount": [l for i in inventories for l in (i.get("pageLinksCount") or [])],
        "pageWidgetCount": [w for i in inventories for w in (i.get("pageWidgetCount") or [])],
        "hasAcroForm": any(i.get("hasAcroForm", False) for i in inventories),
        "acroFormFields": dict(sorted(acro_fields.items())),
        "acroFormFieldCount": sum(i.get("acroFormFieldCount", 0) for i in inventories),
        "formValues": dict(sorted(forms.items())),
        "formFieldEntries": form_entries,
        "formWidgetCount": sum(i["formWidgetCount"] for i in inventories),
        "linksCount": sum(i["linksCount"] for i in inventories),
        "bookmarksCount": sum(i["bookmarksCount"] for i in inventories),
        "attachments": sorted(atts),
        "hasPageLabels": any(i["hasPageLabels"] for i in inventories),
        "hasTags": any(i["hasTags"] for i in inventories),
        "tagElementCount": sum(i["tagElementCount"] for i in inventories),
        "tagCountsByType": dict(sorted(tag_by_type.items())),
        "language": langs[0] if langs else "",
        "altTexts": sorted(alts),
        "documentProperties": dict(sorted(props.items())),
        "hasXmpMetadata": any(i["hasXmpMetadata"] for i in inventories),
        "hasSession": any(i["hasSession"] for i in inventories),
    }


def diff_inventories(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    exclude_generated_links: int = 0,
    exclude_generated_bookmarks: int = 0,
    check_doc_level: bool = True,
) -> list[str]:
    """Produce exact human-readable loss statements derived ONLY from real before/after inventory diffs."""
    losses: list[str] = []

    if before["searchableTextChars"] > 0 and after["searchableTextChars"] < before["searchableTextChars"]:
        losses.append(
            f"searchable_text_lost: {before['searchableTextChars']} -> {after['searchableTextChars']} chars "
            f"({before['searchableTextPages']} -> {after['searchableTextPages']} pages)"
        )

    lost_annots = []
    for subtype, b_cnt in sorted(before["annotationsByType"].items()):
        if subtype in ("Link", "Widget"):
            continue
        a_cnt = after["annotationsByType"].get(subtype, 0)
        if a_cnt < b_cnt:
            lost_annots.append(f"{subtype} ({b_cnt} -> {a_cnt})")
    if lost_annots:
        losses.append(f"annotations_lost: {', '.join(lost_annots)}")

    # E2: Detect lost /AcroForm fillability, renamed fields keeping values, and genuinely lost values
    if check_doc_level and before.get("hasAcroForm") and before.get("acroFormFieldCount", 0) > 0 and not after.get("hasAcroForm"):
        losses.append(f"form_not_fillable: /AcroForm dropped ({before['acroFormFieldCount']} field(s) no longer fillable)")

    # E2/T2: Compare form values cleanly across merged duplicate names & report exact lost value + source/page
    b_entries = before.get("formFieldEntries")
    a_entries = after.get("formFieldEntries")
    if isinstance(b_entries, list) and isinstance(a_entries, list):
        a_val_pool = Counter(str(e.get("value", "")) for e in a_entries if e.get("value"))
        a_exact_pool = Counter((str(e.get("name", "")), str(e.get("value", ""))) for e in a_entries if e.get("value"))
        unmatched_b: list[dict[str, Any]] = []
        for be in b_entries:
            bv = str(be.get("value", ""))
            if not bv:
                continue
            bn = str(be.get("name", ""))
            if a_exact_pool[(bn, bv)] > 0:
                a_exact_pool[(bn, bv)] -= 1
                a_val_pool[bv] -= 1
            else:
                unmatched_b.append(be)
        renamed_pairs: list[str] = []
        truly_lost: list[str] = []
        for be in unmatched_b:
            bn = str(be.get("name", ""))
            bv = str(be.get("value", ""))
            if a_val_pool[bv] > 0:
                a_val_pool[bv] -= 1
                # Matched value under a renamed field (e.g. merged duplicate Total -> doc2_Total)
                renamed_pairs.append(f"{bn}={bv}")
            else:
                loc_parts = []
                if be.get("source") is not None:
                    loc_parts.append(f"src#{be['source']}")
                if be.get("page") is not None:
                    loc_parts.append(f"p.{be['page']}")
                loc_suffix = f" ({', '.join(loc_parts)})" if loc_parts else ""
                truly_lost.append(f"{bn}={bv}{loc_suffix}")
        if renamed_pairs:
            losses.append(
                f"form_fields_renamed: {', '.join(renamed_pairs[:12])}"
                + (f" (+{len(renamed_pairs) - 12} more)" if len(renamed_pairs) > 12 else "")
            )
        if truly_lost:
            losses.append(
                f"form_values_lost: {', '.join(truly_lost[:12])}"
                + (f" (+{len(truly_lost) - 12} more)" if len(truly_lost) > 12 else "")
            )
    else:
        b_vals = before.get("formValues") or {}
        a_vals = after.get("formValues") or {}
        missing_keys = [k for k, bv in sorted(b_vals.items()) if bv and not a_vals.get(k)]
        added_keys = [k for k, av in sorted(a_vals.items()) if av and k not in b_vals]
        renamed_pairs = []
        truly_lost = []
        remaining_added = list(added_keys)
        for old_k in missing_keys:
            bv = b_vals[old_k]
            match_new = next((nk for nk in remaining_added if a_vals.get(nk) == bv), None)
            if match_new is not None:
                remaining_added.remove(match_new)
                renamed_pairs.append(f"{old_k} -> {match_new}")
            else:
                truly_lost.append(f"{old_k}={bv}")
        if renamed_pairs:
            losses.append(
                f"form_fields_renamed: {', '.join(renamed_pairs[:12])}"
                + (f" (+{len(renamed_pairs) - 12} more)" if len(renamed_pairs) > 12 else "")
            )
        if truly_lost:
            losses.append(
                f"form_values_lost: {', '.join(truly_lost[:12])}"
                + (f" (+{len(truly_lost) - 12} more)" if len(truly_lost) > 12 else "")
            )
    if after["formWidgetCount"] < before["formWidgetCount"]:
        losses.append(f"form_widgets_lost: {before['formWidgetCount']} -> {after['formWidgetCount']}")

    eff_after_links = max(0, after["linksCount"] - max(0, exclude_generated_links))
    if eff_after_links < before["linksCount"]:
        losses.append(f"links_lost: {before['linksCount']} -> {eff_after_links}")

    if check_doc_level:
        eff_after_bm = max(0, after["bookmarksCount"] - max(0, exclude_generated_bookmarks))
        if eff_after_bm < before["bookmarksCount"]:
            losses.append(f"bookmarks_lost: {before['bookmarksCount']} -> {eff_after_bm}")

        before_atts = set(before["attachments"])
        after_atts = set(after["attachments"])
        missing_atts = sorted(before_atts - after_atts)
        if missing_atts:
            losses.append(
                f"attachments_lost: {', '.join(missing_atts[:12])}"
                + (f" (+{len(missing_atts) - 12} more)" if len(missing_atts) > 12 else "")
            )

        if before["hasPageLabels"] and not after["hasPageLabels"]:
            losses.append("page_labels_lost: yes -> no")

        # E5/T3: Tag count decreases, per-type tag losses, language changes, and lost /Alt text strings
        b_tags = int(before.get("tagElementCount", 0) or 0)
        a_tags = int(after.get("tagElementCount", 0) or 0)
        if (before["hasTags"] and not after["hasTags"]) or a_tags < b_tags:
            losses.append(f"tags_lost: {b_tags} elements -> {a_tags}")

        b_by_type = before.get("tagCountsByType") or {}
        a_by_type = after.get("tagCountsByType") or {}
        lost_types = [
            f"{role} ({bc} -> {int(a_by_type.get(role, 0) or 0)})"
            for role, bc in sorted(b_by_type.items())
            if int(a_by_type.get(role, 0) or 0) < int(bc or 0)
        ]
        if lost_types:
            losses.append(
                f"tags_by_type_lost: {', '.join(lost_types[:12])}"
                + (f" (+{len(lost_types) - 12} more)" if len(lost_types) > 12 else "")
            )

        b_lang = str(before.get("language") or "").strip()
        a_lang = str(after.get("language") or "").strip()
        if b_lang and b_lang != a_lang:
            losses.append(f"language_changed: {b_lang} -> {a_lang or '(none)'}")

        b_alts = Counter(before.get("altTexts") or [])
        a_alts = Counter(after.get("altTexts") or [])
        missing_alts = []
        for alt_text, bc in sorted(b_alts.items()):
            ac = a_alts.get(alt_text, 0)
            if ac < bc:
                missing_alts.append(f"{alt_text[:40]} ({bc} -> {ac})")
        if missing_alts:
            losses.append(f"alt_text_lost: {', '.join(missing_alts[:8])}" + (f" (+{len(missing_alts) - 8} more)" if len(missing_alts) > 8 else ""))

        # E7: Missing AND changed document properties
        b_props = before.get("documentProperties") or {}
        a_props = after.get("documentProperties") or {}
        lost_props = sorted(k for k in b_props if k not in a_props)
        if before["hasXmpMetadata"] and not after["hasXmpMetadata"]:
            lost_props.append("XMP")
        if lost_props:
            losses.append(f"document_properties_lost: {', '.join(lost_props)}")
        changed_props = sorted(
            f"{k} ({b_props[k]!r} -> {a_props[k]!r})"
            for k in b_props
            if k in a_props and a_props[k] != b_props[k]
        )
        if changed_props:
            losses.append(f"document_properties_changed: {', '.join(changed_props)}")

        if before["hasSession"] and not after["hasSession"]:
            losses.append(
                "embedded_ledgerpdf_session_lost: This copy keeps your marks as comments "
                "but can no longer be edited as a LedgerPDF binder. Your original is unchanged."
            )

    if after["pageCount"] != before["pageCount"]:
        losses.append(f"page_count_changed: {before['pageCount']} -> {after['pageCount']}")

    return losses


def _collect_inputs(operation: str, command: dict[str, Any]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return list of (abs_path, kind) and any plain filenames requiring traversal validation."""
    inputs: list[tuple[str, str]] = []
    filenames: list[str] = []

    if isinstance(command.get("path"), str) and command["path"]:
        inputs.append((command["path"], "pdf"))
    if isinstance(command.get("input_paths"), list):
        for p in command["input_paths"]:
            if isinstance(p, str) and p:
                inputs.append((p, "pdf"))
    if isinstance(command.get("attachment_path"), str) and command["attachment_path"]:
        inputs.append((command["attachment_path"], "file"))
    if isinstance(command.get("name"), str) and command["name"] and operation == "production_attachments_add":
        filenames.append(command["name"])

    def _walk_items(nodes: Any) -> None:
        if not isinstance(nodes, list):
            return
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if "children" in node:
                raise ProductionRefusal(
                    "INVALID_ASSEMBLY_ITEM",
                    "Assembly groups use 'items', not 'children'.",
                )
            if isinstance(node.get("sourcePath"), str) and node["sourcePath"]:
                inputs.append((node["sourcePath"], "pdf"))
            if isinstance(node.get("items"), list):
                _walk_items(node["items"])

    if operation == "production_assemble":
        _walk_items(command.get("items"))

    if operation == "production_portfolio_create":
        for node in (command.get("items") or command.get("files") or []):
            if isinstance(node, dict):
                if isinstance(node.get("sourcePath"), str) and node["sourcePath"]:
                    inputs.append((node["sourcePath"], "file"))
                if node.get("name") is not None:
                    filenames.append(str(node["name"]))

    if operation == "production_bates_batch":
        for doc in (command.get("documents") or []):
            if isinstance(doc, dict):
                if isinstance(doc.get("sourcePath"), str) and doc["sourcePath"]:
                    inputs.append((doc["sourcePath"], "pdf"))
                if doc.get("outputName") is not None:
                    filenames.append(str(doc["outputName"]))

    wm = command.get("watermark")
    if isinstance(wm, dict):
        if isinstance(wm.get("imagePath"), str) and wm["imagePath"]:
            inputs.append((wm["imagePath"], "file"))
        if isinstance(wm.get("pdfPath"), str) and wm["pdfPath"]:
            inputs.append((wm["pdfPath"], "pdf"))

    emb = command.get("embedded_files") or command.get("associated_files")
    if isinstance(emb, list):
        for item in emb:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
                inputs.append((item["path"], "file"))

    if operation == "production_workflow_run":
        for key in ("filename_prefix", "filename_suffix"):
            val = command.get(key)
            if isinstance(val, str) and ("\x00" in val or "/" in val or "\\" in val or ":" in val or ".." in val):
                raise ProductionRefusal("INVALID_FILENAME", f"{key} contains disallowed path characters.")

    return inputs, filenames


def _inject_hashes(operation: str, command: dict[str, Any], input_hashes: dict[str, str]) -> dict[str, Any]:
    next_cmd = dict(command)
    lookup = lambda p: input_hashes.get(os.path.realpath(require_absolute_path(str(p))))
    if isinstance(next_cmd.get("path"), str):
        next_cmd["expected_sha256"] = lookup(next_cmd["path"])
    if isinstance(next_cmd.get("attachment_path"), str):
        next_cmd["attachment_expected_sha256"] = lookup(next_cmd["attachment_path"])
    if isinstance(next_cmd.get("documents"), list):
        next_cmd["documents"] = [
            {**d, "expectedSha256": lookup(d["sourcePath"])} if isinstance(d, dict) and isinstance(d.get("sourcePath"), str) else d
            for d in next_cmd["documents"]
        ]
    if operation == "production_portfolio_create":
        for k in ("items", "files"):
            if isinstance(next_cmd.get(k), list):
                next_cmd[k] = [
                    {**d, "expectedSha256": lookup(d["sourcePath"])} if isinstance(d, dict) and isinstance(d.get("sourcePath"), str) else d
                    for d in next_cmd[k]
                ]
    if operation == "production_assemble" and isinstance(next_cmd.get("items"), list):
        def _attach(nodes: list[Any]) -> list[Any]:
            out = []
            for n in nodes:
                if not isinstance(n, dict):
                    out.append(n)
                    continue
                nc = dict(n)
                if isinstance(nc.get("sourcePath"), str):
                    nc["expectedSha256"] = lookup(nc["sourcePath"])
                if isinstance(nc.get("items"), list):
                    nc["items"] = _attach(nc["items"])
                out.append(nc)
            return out
        next_cmd["items"] = _attach(next_cmd["items"])
    if isinstance(next_cmd.get("watermark"), dict):
        wm = dict(next_cmd["watermark"])
        if isinstance(wm.get("imagePath"), str):
            wm["imageExpectedSha256"] = lookup(wm["imagePath"])
        if isinstance(wm.get("pdfPath"), str):
            wm["pdfExpectedSha256"] = lookup(wm["pdfPath"])
        next_cmd["watermark"] = wm
    if isinstance(next_cmd.get("embedded_files"), list):
        next_cmd["embedded_files"] = [
            {**ef, "expectedSha256": lookup(ef["path"])} if isinstance(ef, dict) and isinstance(ef.get("path"), str) else ef
            for ef in next_cmd["embedded_files"]
        ]
    if operation == "production_workflow_run":
        next_cmd["expected_sha256s"] = dict(input_hashes)
    return next_cmd


def _diff_assembly_by_provenance(
    before_invs: list[dict[str, Any]],
    after_full: dict[str, Any],
    provenance: dict[str, Any],
) -> list[str]:
    """E3/E4: Compare each assembled source document ONLY against its own output pages, excluding generated items."""
    losses: list[str] = []
    sources_prov = provenance.get("sources") or []
    gen_bm = int(provenance.get("generatedBookmarkCount", 0) or 0)
    gen_links = int(provenance.get("generatedLinkCount", 0) or 0)
    gen_pages = set(provenance.get("generatedPageIndices") or [])

    for sp in sources_prov:
        sidx = int(sp["sourceIndex"])
        if sidx >= len(before_invs):
            continue
        b_inv = before_invs[sidx]
        # T4: Check whether any source page index is absent from the assembled result
        if "sourcePages" in sp and sp.get("sourcePages") is not None:
            expected_pages = set(range(b_inv["pageCount"]))
            used_pages = {int(p) for p in sp["sourcePages"]}
            missing_pages = sorted(p + 1 for p in (expected_pages - used_pages))
            if missing_pages:
                prefix = f"[source #{sidx + 1}] " if len(sources_prov) > 1 else ""
                lbl = f"{prefix}source_pages_missing: p.{', p.'.join(str(mp) for mp in missing_pages[:12])}"
                if len(missing_pages) > 12:
                    lbl += f" (+{len(missing_pages) - 12} more)"
                if lbl not in losses:
                    losses.append(lbl)
        out_pages = [i for i in (sp.get("outputPageIndices") or []) if i not in gen_pages]
        a_slice = _slice_inventory(after_full, out_pages)
        src_losses = diff_inventories(b_inv, a_slice, check_doc_level=False)
        for sl in src_losses:
            label = f"[source #{sidx + 1}] {sl}" if len(sources_prov) > 1 else sl
            if label not in losses:
                losses.append(label)

    # Doc-level aggregate check excluding generated bookmarks/links/pages
    b_agg = aggregate_inventories(before_invs)
    non_gen_pages = [i for i in range(after_full["pageCount"]) if i not in gen_pages]
    a_non_gen = _slice_inventory(after_full, non_gen_pages)
    doc_losses = diff_inventories(
        b_agg,
        a_non_gen,
        exclude_generated_links=gen_links,
        exclude_generated_bookmarks=gen_bm,
        check_doc_level=True,
    )
    for dl in doc_losses:
        if any(dl.startswith(pfx) for pfx in ("searchable_text_lost", "annotations_lost", "links_lost", "form_widgets_lost", "page_count_changed")):
            continue
        if dl not in losses:
            losses.append(dl)
    return losses


def _simulate_real_losses(
    operation: str,
    bound_cmd: dict[str, Any],
    input_hashes: dict[str, str],
    before_invs: list[dict[str, Any]],
    *,
    is_signed_input: bool,
    before_inv_by_path: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[str], dict[str, Any], list[str], list[str], list[str], dict[str, Any]]:
    """Run operation to a private temp dir, diff per-source inventories via exact provenance, and remove temp dir."""
    from .cli_dispatch import _dispatch

    warnings: list[str] = []
    step_errors: list[str] = []
    required_confirmations: list[str] = []
    extra_meta: dict[str, Any] = {}
    before_agg = aggregate_inventories(before_invs)

    if operation == "production_attachments_extract":
        # S10: read-only extraction leaves the source PDF untouched (even if signed)
        return [], {"before": before_agg, "after": before_agg}, warnings, step_errors, required_confirmations, extra_meta

    if is_signed_input:
        raise ProductionRefusal("SIGNED_PDF", f"Cannot perform previewing {operation} on a digitally signed PDF.")

    with tempfile.TemporaryDirectory(prefix=_PREVIEW_DIR_PREFIX) as tmp_str:
        try:
            os.chmod(tmp_str, 0o700)
        except OSError:
            pass
        tmp_dir = Path(os.path.realpath(tmp_str))
        # E8: write LedgerPDF ownership marker so a crashed preview dir can be safely cleaned later
        try:
            (tmp_dir / _PREVIEW_OWNER_MARKER).write_text(
                json.dumps({"pid": os.getpid(), "createdAt": time.time()}),
                encoding="utf-8",
            )
        except OSError:
            pass

        sim_cmd = dict(bound_cmd)
        sim_cmd.pop("authorized_inputs", None)
        sim_cmd.pop("approved_output_roots", None)

        with production_io_context(dict(input_hashes), [str(tmp_dir)]):
            if operation == "production_bates_batch":
                sim_out_dir = tmp_dir / "bates"
                sim_cmd["output_dir"] = str(sim_out_dir)
                sim_res = _dispatch(operation, sim_cmd)
                losses: list[str] = []
                after_invs: list[dict[str, Any]] = []
                # E4: match each manifest entry to its exact sourceIndex (NEVER by filename!)
                overlap_docs: list[str] = []
                for entry in (sim_res.get("manifest") or []):
                    out_p = Path(entry["outputPath"])
                    if not out_p.is_file():
                        continue
                    if int(entry.get("collisionCount", 0) or 0) > 0:
                        overlap_docs.append(str(entry.get("sourceName", "document")))
                    sidx = int(entry.get("sourceIndex", 0))
                    a_inv = inventory_pdf_bytes(out_p.read_bytes())
                    after_invs.append(a_inv)
                    if sidx < len(before_invs):
                        for sl in diff_inventories(before_invs[sidx], a_inv):
                            label = f"[doc #{sidx + 1} {entry.get('sourceName', '')}] {sl}" if len(before_invs) > 1 else sl
                            if label not in losses:
                                losses.append(label)
                if overlap_docs:
                    warnings.append(
                        f"mark_text_overlap: New Bates text overlaps existing text in {', '.join(overlap_docs[:8])}"
                    )
                    if "confirm_overlap" not in required_confirmations:
                        required_confirmations.append("confirm_overlap")
                after_agg = aggregate_inventories(after_invs) if after_invs else before_agg
                return losses, {"before": before_agg, "after": after_agg}, warnings, step_errors, required_confirmations, extra_meta

            if operation == "production_workflow_run":
                sim_out_dir = tmp_dir / "wf"
                sim_ckpt = tmp_dir / ".preview.ckpt.json"
                sim_cmd["output_dir"] = str(sim_out_dir)
                sim_cmd["checkpoint_path"] = str(sim_ckpt)
                sim_cmd["dry_run"] = False
                sim_cmd["resume"] = False
                sim_cmd["start_over"] = False
                sim_cmd["collision_policy"] = "suffix"
                sim_res = _dispatch(operation, sim_cmd)

                # R2: ALWAYS report step errors regardless of whether losses also exist!
                for entry in (sim_res.get("logs") or []):
                    if entry.get("status") == "error":
                        msg = f"workflow_step_error ({entry.get('file')}): {entry.get('error')}"
                        step_errors.append(msg)
                        warnings.append(msg)

                wf_losses: list[str] = []
                wf_def = PREDEFINED_WORKFLOWS.get(str(sim_cmd.get("workflow_id") or sim_cmd.get("workflow")))
                steps = list(wf_def["steps"]) if wf_def else []
                has_assemble = any(s.get("type") == "assemble" for s in steps)
                if has_assemble:
                    prov = sim_res.get("provenance") or {}
                    final_pdf = None
                    for entry in (sim_res.get("logs") or []):
                        for of in reversed(entry.get("outputFiles") or []):
                            if str(of.get("outputPath", "")).lower().endswith(".pdf") and Path(of["outputPath"]).is_file():
                                final_pdf = Path(of["outputPath"])
                                break
                    if final_pdf is not None:
                        final_inv = inventory_pdf_bytes(final_pdf.read_bytes())
                        if prov.get("sources"):
                            wf_losses.extend(_diff_assembly_by_provenance(before_invs, final_inv, prov))
                        else:
                            wf_losses.extend(diff_inventories(before_agg, final_inv))
                        return wf_losses, {"before": before_agg, "after": final_inv}, warnings, step_errors, required_confirmations, extra_meta
                    return wf_losses, {"before": before_agg, "after": before_agg}, warnings, step_errors, required_confirmations, extra_meta

                # E4/T5: Match each source document ONLY to its own outputFiles from the workflow log
                step_after_invs: list[dict[str, Any]] = []
                inv_by_path = before_inv_by_path or {}
                for entry in (sim_res.get("logs") or []):
                    sp_key = os.path.realpath(str(entry.get("sourcePath", ""))) if entry.get("sourcePath") else ""
                    sidx = entry.get("sourceIndex")
                    cur_inv = inv_by_path.get(sp_key)
                    if cur_inv is None and isinstance(sidx, int) and (0 <= sidx < len(before_invs)):
                        cur_inv = before_invs[sidx]
                    if cur_inv is None:
                        continue
                    produced_any = False
                    for of in (entry.get("outputFiles") or []):
                        out_p = Path(str(of.get("outputPath", "")))
                        if not out_p.name.lower().endswith(".pdf") or not out_p.is_file():
                            continue
                        produced_any = True
                        next_inv = inventory_pdf_bytes(out_p.read_bytes())
                        step_losses = diff_inventories(cur_inv, next_inv)
                        for sl in step_losses:
                            tagged = f"[#{int(sidx or 0) + 1} {entry.get('file')}] [step {int(of.get('stepIndex', 0)) + 1}:{of.get('step')}]: {sl}"
                            if tagged not in wf_losses:
                                wf_losses.append(tagged)
                        cur_inv = next_inv
                    if produced_any:
                        step_after_invs.append(cur_inv)
                after_agg = aggregate_inventories(step_after_invs) if step_after_invs else before_agg
                return wf_losses, {"before": before_agg, "after": after_agg}, warnings, step_errors, required_confirmations, extra_meta

            # Single PDF output operations
            sim_out = tmp_dir / "preview_out.pdf"
            sim_cmd["output"] = str(sim_out)
            if operation in ("production_cleanup_apply", "production_cleanup_ocr"):
                opts = sim_cmd.get("options") or {}
                needs_confirm = bool(
                    opts.get("adaptiveBw")
                    or sim_cmd.get("exclude_blank_pages")
                    or opts.get("removeBorder")
                    or opts.get("reduceBleedThrough")
                )
                if needs_confirm and not sim_cmd.get("confirm_destructive"):
                    warnings.append("confirm_destructive_required_on_apply")
                    required_confirmations.append("confirm_destructive")
                sim_cmd["confirm_destructive"] = True
            if operation == "production_cleanup_ocr":
                sim_cmd["run_ocr"] = False
                warnings.append("OCR has not run yet (skipped during preview).")

            sim_res = _dispatch(operation, sim_cmd)
            if operation == "production_assemble":
                if sim_res.get("emptyGroups"):
                    extra_meta["emptyGroups"] = sim_res["emptyGroups"]
                if sim_res.get("zeroPageDocuments"):
                    extra_meta["zeroPageDocuments"] = sim_res["zeroPageDocuments"]
                for w in (sim_res.get("warnings") or []):
                    warnings.append(str(w))
                if not sim_out.is_file():
                    raise ProductionRefusal("PREVIEW_FAILED", "Dry-run preview produced no output for production_assemble.")
                after_inv = inventory_pdf_bytes(sim_out.read_bytes())
                prov = sim_res.get("provenance") or {}
                if prov.get("sources"):
                    losses = _diff_assembly_by_provenance(before_invs, after_inv, prov)
                else:
                    losses = diff_inventories(before_agg, after_inv)
                return losses, {"before": before_agg, "after": after_inv}, warnings, step_errors, required_confirmations, extra_meta

            if operation == "production_regenerate_toc":
                if not sim_out.is_file():
                    raise ProductionRefusal("PREVIEW_FAILED", "Dry-run preview produced no output for production_regenerate_toc.")
                after_inv = inventory_pdf_bytes(sim_out.read_bytes())
                prov = sim_res.get("provenance") or {}
                old_toc = int(prov.get("oldTocPages", 0) or 0)
                new_toc = int(prov.get("newTocPages", 0) or 0)
                gen_links = int(prov.get("generatedLinkCount", 0) or 0)
                b_slice = _slice_inventory(before_agg, list(range(old_toc, before_agg["pageCount"]))) if old_toc else before_agg
                a_slice = _slice_inventory(after_inv, list(range(new_toc, after_inv["pageCount"]))) if new_toc else after_inv
                # T10/X9: b_slice and a_slice already exclude TOC pages, so do NOT subtract gen_links a second time.
                losses = diff_inventories(b_slice, a_slice, exclude_generated_links=0)
                dropped_toc = sim_res.get("droppedTocComments") or []
                if dropped_toc:
                    losses.append(
                        f"toc_comments_deleted: {len(dropped_toc)} comment(s) on old contents page(s) will be deleted"
                    )
                for tw in (sim_res.get("warnings") or []):
                    warnings.append(str(tw))
                return losses, {"before": before_agg, "after": after_inv}, warnings, step_errors, required_confirmations, extra_meta

            if operation == "production_portfolio_create":
                item_count = int(sim_res.get("itemCount", 0))
                expected_count = len(sim_cmd.get("items") or sim_cmd.get("files") or [])
                losses = []
                if item_count < expected_count:
                    losses.append(f"portfolio_items_lost: {expected_count} -> {item_count}")
                after_inv = inventory_pdf_bytes(sim_out.read_bytes()) if sim_out.is_file() else before_agg
                return losses, {"before": before_agg, "after": after_inv}, warnings, step_errors, required_confirmations, extra_meta

            if not sim_out.is_file():
                raise ProductionRefusal("PREVIEW_FAILED", f"Dry-run preview produced no output for {operation}.")
            after_inv = inventory_pdf_bytes(sim_out.read_bytes())
            losses = diff_inventories(before_agg, after_inv)
            if operation == "production_marks_apply" and int(sim_res.get("collisionCount", 0) or 0) > 0:
                # N2: Disclose overlap with existing text (including marks from earlier runs) and require confirmation.
                col_pages = sorted({int(c.get("page", 1)) for c in (sim_res.get("collisions") or []) if isinstance(c, dict)})
                pg_label = ", ".join(f"p.{pg}" for pg in col_pages[:12]) if col_pages else "document"
                warnings.append(
                    f"mark_text_overlap: New header, footer, or Bates text overlaps existing text on {pg_label}."
                )
                if "confirm_overlap" not in required_confirmations:
                    required_confirmations.append("confirm_overlap")
            if operation == "production_deskew":
                # X10: Disclose any annotations that could not be moved with the deskewed image.
                unmoved_list: list[str] = []
                for pg_r in (sim_res.get("pages") or []):
                    unm = pg_r.get("unmovedAnnotations") or []
                    if unm:
                        unmoved_list.append(f"p.{pg_r.get('page')}: {', '.join(str(x) for x in unm)}")
                if unmoved_list:
                    msg = f"deskew_unmoved_comments: {'; '.join(unmoved_list)}"
                    losses.append(msg)
                    warnings.append(msg)
            if operation == "production_tile_poster":
                # T4: Report any source pages omitted from poster tiling
                if "sourcePageIndices" in sim_res and sim_res.get("sourcePageIndices") is not None:
                    used_tp = {int(p) for p in sim_res["sourcePageIndices"]}
                    missing_tp = sorted(p + 1 for p in (set(range(before_agg["pageCount"])) - used_tp))
                    if missing_tp:
                        lbl = f"source_pages_missing: p.{', p.'.join(str(mp) for mp in missing_tp[:12])}"
                        if len(missing_tp) > 12:
                            lbl += f" (+{len(missing_tp) - 12} more)"
                        losses.append(lbl)
                elif int(sim_res.get("sourcePages", before_agg["pageCount"])) < before_agg["pageCount"]:
                    losses.append(f"source_pages_missing: {before_agg['pageCount'] - int(sim_res['sourcePages'])} page(s) omitted")
            if operation in ("production_impose_nup", "production_impose_booklet", "production_tile_poster"):
                non_link_annots = sum(v for k, v in (before_agg.get("annotationsByType") or {}).items() if k != "Link")
                if non_link_annots > 0 or before_agg.get("formWidgetCount", 0) > 0 or before_agg.get("acroFormFieldCount", 0) > 0:
                    losses = ["comments and form fields become part of the page", *[l for l in losses if l != "comments and form fields become part of the page"]]
            return losses, {"before": before_agg, "after": after_inv}, warnings, step_errors, required_confirmations, extra_meta


def preview_production_operation(operation: str, command: dict[str, Any]) -> dict[str, Any]:
    """Validate every path, hash all inputs, execute real temp-file dry-run, and report exact losses."""
    cleanup_stale_preview_dirs()
    inputs, filenames = _collect_inputs(operation, command)
    for fn in filenames:
        validate_safe_filename(fn, label="outputName/name")

    if operation == "production_workflow_run":
        wf_id = command.get("workflow_id") or command.get("workflow")
        if not isinstance(wf_id, str) or wf_id not in PREDEFINED_WORKFLOWS:
            raise ProductionRefusal("UNKNOWN_WORKFLOW", f"Unknown workflow: {wf_id!r}")

    input_hashes: dict[str, str] = {}
    before_invs: list[dict[str, Any]] = []
    before_inv_by_path: dict[str, dict[str, Any]] = {}
    preview_step_errors: list[str] = []
    preview_warnings: list[str] = []
    input_files_resolved: list[Path] = []
    input_fps: list[dict[str, Any]] = []
    will_change: list[str] = []
    total_pages = 0
    any_signed = False
    skip_sig_refusal = operation in _READ_ONLY_ON_SIGNED_OPS
    is_batch_workflow = operation == "production_workflow_run"

    for raw_p, kind in inputs:
        abs_raw = require_absolute_path(raw_p, label="Preview input")
        resolved = os.path.realpath(abs_raw)
        if kind == "pdf":
            data, digest = read_snapshot(abs_raw, operation=f"Preview {operation}")
            input_hashes[resolved] = digest
            rp = Path(resolved)
            input_files_resolved.append(rp)
            input_fps.append(_file_fingerprint(rp, digest))
            if is_batch_workflow:
                # T5: In batch workflows, corrupt/encrypted/signed PDFs become per-file errors while good files proceed.
                try:
                    with open_pdf_bytes(data) as pdf:
                        if not skip_sig_refusal:
                            refuse_if_signed(pdf, f"previewing {operation}")
                        else:
                            from .common import detect_signatures
                            any_signed = any_signed or detect_signatures(pdf)["signed"]
                        total_pages += len(pdf.pages)
                    inv = inventory_pdf_bytes(data)
                    before_invs.append(inv)
                    before_inv_by_path[resolved] = inv
                except (ProductionRefusal, pikepdf.PdfError, OSError) as exc:
                    msg = f"workflow_step_error ({rp.name}): {exc}"
                    if msg not in preview_step_errors:
                        preview_step_errors.append(msg)
                    if msg not in preview_warnings:
                        preview_warnings.append(msg)
            else:
                with open_pdf_bytes(data) as pdf:
                    if not skip_sig_refusal:
                        refuse_if_signed(pdf, f"previewing {operation}")
                    else:
                        from .common import detect_signatures
                        any_signed = any_signed or detect_signatures(pdf)["signed"]
                    total_pages += len(pdf.pages)
                inv = inventory_pdf_bytes(data)
                before_invs.append(inv)
                before_inv_by_path[resolved] = inv
        else:
            _data, digest = read_authorized_file_bytes(abs_raw, is_pdf=False, operation=f"Preview {operation}")
            input_hashes[resolved] = digest

    if not input_hashes:
        raise ProductionRefusal("MISSING_SOURCE", f"{operation} requires at least one input file.")

    # Destination check (R6: allow in-root output_dir symlink; still refuse escaping/dangling links)
    output_file = command.get("output")
    output_dir = command.get("output_dir")
    destination = ""
    checkpoint_out: str | None = None
    existing_job_checkpoint: dict[str, Any] | None = None
    if operation in _DIR_OUTPUT_OPS:
        if not isinstance(output_dir, str) or not output_dir.strip():
            raise ProductionRefusal("MISSING_OUTPUT", f"{operation} requires output_dir.")
        dest_dir = safe_output_dir(output_dir, create=False, allow_existing_symlink=True)
        destination = str(dest_dir)
        if operation == "production_bates_batch":
            plan_bates_batch_outputs(list(command.get("documents") or []), dest_dir, create_dir=False)
        if operation == "production_workflow_run":
            wf_id = str(command.get("workflow_id") or command.get("workflow"))
            caller_ckpt = command.get("checkpoint_path")
            resume_flag = bool(command.get("resume", False))
            start_over_flag = bool(command.get("start_over", False))
            if not caller_ckpt and not resume_flag and not start_over_flag:
                existing_job_checkpoint = inspect_job_checkpoint(dest_dir, wf_id, input_fps)
                if existing_job_checkpoint is not None:
                    checkpoint_out = existing_job_checkpoint["path"]
                else:
                    ckpt_file, _, _, _ = validate_and_load_checkpoint(
                        None,
                        dest_dir,
                        wf_id,
                        input_files_resolved,
                        input_fps,
                        resume=False,
                        start_over=False,
                        dry_run=True,
                    )
                    checkpoint_out = str(ckpt_file)
            else:
                ckpt_file, _, _, _ = validate_and_load_checkpoint(
                    caller_ckpt,
                    dest_dir,
                    wf_id,
                    input_files_resolved,
                    input_fps,
                    resume=resume_flag,
                    start_over=start_over_flag,
                    dry_run=True,
                )
                checkpoint_out = str(ckpt_file)
    elif isinstance(output_file, str) and output_file.strip():
        dest_p = safe_output_file(output_file, allow_existing_for_resume=False, create_parent=False)
        destination = str(dest_p)
        if destination in input_hashes:
            raise ProductionRefusal("OVERWRITE_REFUSED", "Output path cannot overwrite an input file.")
    else:
        raise ProductionRefusal("MISSING_OUTPUT", f"{operation} requires output path.")

    will_change.append(f"Execute {operation} writing separate output to {Path(destination).name}")
    if total_pages:
        will_change.append(f"Input PDF total pages inspected: {total_pages}")
    if checkpoint_out:
        will_change.append(f"Checkpoint file: {checkpoint_out}")

    bound_cmd = _inject_hashes(operation, command, input_hashes)
    potential_losses, loss_inventory, warnings, step_errors, required_confirmations, extra_meta = _simulate_real_losses(
        operation,
        bound_cmd,
        input_hashes,
        before_invs,
        is_signed_input=any_signed and not skip_sig_refusal,
        before_inv_by_path=before_inv_by_path,
    )
    for pse in preview_step_errors:
        if pse not in step_errors:
            step_errors.append(pse)
    for pw in preview_warnings:
        if pw not in warnings:
            warnings.append(pw)
    if existing_job_checkpoint is not None:
        if existing_job_checkpoint.get("corrupt"):
            warnings.append("damaged_checkpoint_exists: choose Start over to reset")
        else:
            warnings.append("unfinished_checkpoint_exists: choose Resume or Start over")

    result: dict[str, Any] = {
        "operation": operation,
        "inputHashes": input_hashes,
        "destination": destination,
        "willChange": will_change,
        "potentialLosses": potential_losses,
        "lossInventory": loss_inventory,
        "warnings": warnings,
        "stepErrors": step_errors,
        "requiredConfirmations": required_confirmations,
        "sourcePageCount": total_pages,
        "dryRun": True,
        **extra_meta,
    }
    if checkpoint_out:
        result["checkpointPath"] = checkpoint_out
    if existing_job_checkpoint is not None:
        result["existingJobCheckpoint"] = existing_job_checkpoint
    return result
