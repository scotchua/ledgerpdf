"""Real dry-run engine preview with temp-file execution and exact structural loss inventory (S1/S2/S3/S4/S6/S10/S11)."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import tempfile
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name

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
    temporary_output_root,
    validate_safe_filename,
)
from .marks_bates import plan_bates_batch_outputs
from .workflows import PREDEFINED_WORKFLOWS, _file_fingerprint, validate_and_load_checkpoint

_SESSION_ATTACHMENT = "workpaper.session.json"
_INFO_KEYS = ("/Title", "/Author", "/Subject", "/Keywords", "/Creator", "/Producer")
_DIR_OUTPUT_OPS = frozenset({
    "production_bates_batch",
    "production_attachments_extract",
    "production_workflow_run",
})
_READ_ONLY_ON_SIGNED_OPS = frozenset({
    "production_attachments_extract",
})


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


def _count_struct_elements(pdf: pikepdf.Pdf) -> int:
    root = pdf.Root.get("/StructTreeRoot")
    if not isinstance(root, Dictionary):
        return 0
    seen: set[tuple[int, int] | int] = set()
    stack: list[Any] = [root.get("/K")]
    count = 0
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
            if "/K" in cur:
                stack.append(cur.get("/K"))
    return count


def _collect_form_values(pdf: pikepdf.Pdf) -> tuple[dict[str, str], int]:
    values: dict[str, str] = {}
    widgets = 0
    visited: set[tuple[int, int] | int] = set()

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
            for k in kids:
                _walk_field(k, full_name, depth + 1)
            return
        v = node.get("/V")
        if v is not None:
            sv = str(v).strip()
            if sv:
                values[full_name or f"field_{len(values) + 1}"] = sv

    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary) and isinstance(acro.get("/Fields"), Array):
        for f in acro.get("/Fields"):
            _walk_field(f, "", 0)

    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
                    widgets += 1
                    t = str(a.get("/T", "")) if "/T" in a else ""
                    v = a.get("/V")
                    if v is not None and str(v).strip() and t and t not in values:
                        values[t] = str(v).strip()
    return values, widgets


def inventory_pdf_bytes(data: bytes) -> dict[str, Any]:
    """Compute a complete structural inventory of PDF bytes for real before/after loss diffs (S6)."""
    texts = extract_all_text(data)
    text_chars = sum(len("".join(t.split())) for t in texts)
    text_pages = sum(1 for t in texts if t.strip())
    annots_by_type: dict[str, int] = {}
    links_count = 0

    with open_pdf_bytes(data) as pdf:
        page_count = len(pdf.pages)
        for pg in pdf.pages:
            annots = pg.obj.get("/Annots")
            if isinstance(annots, Array):
                for a in annots:
                    if not isinstance(a, Dictionary):
                        continue
                    sub = str(a.get("/Subtype", "/Unknown")).lstrip("/") or "Unknown"
                    annots_by_type[sub] = annots_by_type.get(sub, 0) + 1
                    if sub == "Link":
                        links_count += 1
        form_values, widget_count = _collect_form_values(pdf)
        bookmarks_count = _count_outline_items(pdf)
        attachments = sorted(str(n) for n in pdf.attachments.keys() if str(n) != _SESSION_ATTACHMENT)
        has_page_labels = "/PageLabels" in pdf.Root
        has_tags = "/StructTreeRoot" in pdf.Root
        tag_count = _count_struct_elements(pdf) if has_tags else 0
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
        "annotationsByType": dict(sorted(annots_by_type.items())),
        "formValues": dict(sorted(form_values.items())),
        "formWidgetCount": widget_count,
        "linksCount": links_count,
        "bookmarksCount": bookmarks_count,
        "attachments": attachments,
        "hasPageLabels": has_page_labels,
        "hasTags": has_tags,
        "tagElementCount": tag_count,
        "documentProperties": dict(sorted(doc_props.items())),
        "hasXmpMetadata": has_xmp,
        "hasSession": has_session,
    }


def aggregate_inventories(inventories: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum/merge multiple PDF inventories (used for multi-doc assemble, Bates batch, workflows)."""
    if not inventories:
        return {
            "pageCount": 0,
            "searchableTextChars": 0,
            "searchableTextPages": 0,
            "annotationsByType": {},
            "formValues": {},
            "formWidgetCount": 0,
            "linksCount": 0,
            "bookmarksCount": 0,
            "attachments": [],
            "hasPageLabels": False,
            "hasTags": False,
            "tagElementCount": 0,
            "documentProperties": {},
            "hasXmpMetadata": False,
            "hasSession": False,
        }
    if len(inventories) == 1:
        return inventories[0]
    annots: dict[str, int] = {}
    forms: dict[str, str] = {}
    atts: set[str] = set()
    props: dict[str, str] = {}
    for idx, inv in enumerate(inventories):
        for k, v in inv["annotationsByType"].items():
            annots[k] = annots.get(k, 0) + int(v)
        for k, v in inv["formValues"].items():
            fkey = k if k not in forms else f"{k}#{idx + 1}"
            forms[fkey] = v
        atts.update(inv["attachments"])
        for k, v in inv["documentProperties"].items():
            if k not in props:
                props[k] = v
    return {
        "pageCount": sum(i["pageCount"] for i in inventories),
        "searchableTextChars": sum(i["searchableTextChars"] for i in inventories),
        "searchableTextPages": sum(i["searchableTextPages"] for i in inventories),
        "annotationsByType": dict(sorted(annots.items())),
        "formValues": dict(sorted(forms.items())),
        "formWidgetCount": sum(i["formWidgetCount"] for i in inventories),
        "linksCount": sum(i["linksCount"] for i in inventories),
        "bookmarksCount": sum(i["bookmarksCount"] for i in inventories),
        "attachments": sorted(atts),
        "hasPageLabels": any(i["hasPageLabels"] for i in inventories),
        "hasTags": any(i["hasTags"] for i in inventories),
        "tagElementCount": sum(i["tagElementCount"] for i in inventories),
        "documentProperties": dict(sorted(props.items())),
        "hasXmpMetadata": any(i["hasXmpMetadata"] for i in inventories),
        "hasSession": any(i["hasSession"] for i in inventories),
    }


def diff_inventories(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Produce exact human-readable loss statements derived ONLY from real before/after inventory diffs (S6)."""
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

    lost_values = [k for k, bv in sorted(before["formValues"].items()) if bv and not after["formValues"].get(k)]
    if lost_values:
        losses.append(f"form_values_lost: {', '.join(lost_values[:12])}" + (f" (+{len(lost_values) - 12} more)" if len(lost_values) > 12 else ""))
    if after["formWidgetCount"] < before["formWidgetCount"]:
        losses.append(f"form_widgets_lost: {before['formWidgetCount']} -> {after['formWidgetCount']}")

    if after["linksCount"] < before["linksCount"]:
        losses.append(f"links_lost: {before['linksCount']} -> {after['linksCount']}")

    if after["bookmarksCount"] < before["bookmarksCount"]:
        losses.append(f"bookmarks_lost: {before['bookmarksCount']} -> {after['bookmarksCount']}")

    before_atts = set(before["attachments"])
    after_atts = set(after["attachments"])
    missing_atts = sorted(before_atts - after_atts)
    if missing_atts:
        losses.append(f"attachments_lost: {', '.join(missing_atts[:12])}" + (f" (+{len(missing_atts) - 12} more)" if len(missing_atts) > 12 else ""))

    if before["hasPageLabels"] and not after["hasPageLabels"]:
        losses.append("page_labels_lost: yes -> no")

    if before["hasTags"] and not after["hasTags"]:
        losses.append(f"tags_lost: {before['tagElementCount']} elements -> 0")

    lost_props = sorted(k for k in before["documentProperties"] if k not in after["documentProperties"])
    if before["hasXmpMetadata"] and not after["hasXmpMetadata"]:
        lost_props.append("XMP")
    if lost_props:
        losses.append(f"document_properties_lost: {', '.join(lost_props)}")

    if before["hasSession"] and not after["hasSession"]:
        losses.append("embedded_ledgerpdf_session_lost: yes -> no")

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


def _simulate_real_losses(
    operation: str,
    bound_cmd: dict[str, Any],
    input_hashes: dict[str, str],
    before_invs: list[dict[str, Any]],
    *,
    is_signed_input: bool,
) -> tuple[list[str], dict[str, Any], list[str], dict[str, Any]]:
    """Run the operation to a private temp dir, diff actual inventories, and delete the temp dir (S6)."""
    from .cli_dispatch import _dispatch

    warnings: list[str] = []
    extra_meta: dict[str, Any] = {}
    before_agg = aggregate_inventories(before_invs)

    if operation == "production_attachments_extract":
        # S10: read-only extraction leaves the source PDF untouched (even if signed)
        return [], {"before": before_agg, "after": before_agg}, warnings, extra_meta

    if is_signed_input:
        raise ProductionRefusal("SIGNED_PDF", f"Cannot perform previewing {operation} on a digitally signed PDF.")

    with tempfile.TemporaryDirectory(prefix="ledgerpdf-preview-") as tmp_str:
        try:
            os.chmod(tmp_str, 0o700)
        except OSError:
            pass
        tmp_dir = Path(os.path.realpath(tmp_str))
        sim_cmd = dict(bound_cmd)
        sim_cmd.pop("authorized_inputs", None)
        sim_cmd.pop("approved_output_roots", None)

        with production_io_context(dict(input_hashes), [str(tmp_dir)]):
            if operation == "production_bates_batch":
                sim_out_dir = tmp_dir / "bates"
                sim_cmd["output_dir"] = str(sim_out_dir)
                sim_res = _dispatch(operation, sim_cmd)
                after_invs = [
                    inventory_pdf_bytes(Path(entry["outputPath"]).read_bytes())
                    for entry in (sim_res.get("manifest") or [])
                    if Path(entry["outputPath"]).is_file()
                ]
                after_agg = aggregate_inventories(after_invs)
                losses = diff_inventories(before_agg, after_agg)
                return losses, {"before": before_agg, "after": after_agg}, warnings, extra_meta

            if operation == "production_workflow_run":
                sim_out_dir = tmp_dir / "wf"
                sim_ckpt = tmp_dir / ".preview.ckpt.json"
                sim_cmd["output_dir"] = str(sim_out_dir)
                sim_cmd["checkpoint_path"] = str(sim_ckpt)
                sim_cmd["dry_run"] = False
                sim_cmd["resume"] = False
                sim_cmd["collision_policy"] = "suffix"
                sim_res = _dispatch(operation, sim_cmd)
                wf_losses: list[str] = []
                # Sum losses across every step output vs input PDF
                wf_def = PREDEFINED_WORKFLOWS.get(str(sim_cmd.get("workflow_id") or sim_cmd.get("workflow")))
                steps = list(wf_def["steps"]) if wf_def else []
                has_assemble = any(s.get("type") == "assemble" for s in steps)
                if has_assemble:
                    produced_pdfs = sorted(sim_out_dir.glob("*.pdf"))
                    if produced_pdfs:
                        final_inv = inventory_pdf_bytes(produced_pdfs[-1].read_bytes())
                        wf_losses.extend(diff_inventories(before_agg, final_inv))
                        return wf_losses, {"before": before_agg, "after": final_inv}, warnings, extra_meta
                    return [], {"before": before_agg, "after": before_agg}, warnings, extra_meta

                step_after_invs: list[dict[str, Any]] = []
                for idx, raw_in in enumerate(sim_cmd.get("input_paths") or []):
                    in_path = Path(os.path.realpath(str(raw_in)))
                    in_inv = before_invs[idx] if idx < len(before_invs) else None
                    if in_inv is None:
                        continue
                    stem = in_path.stem
                    prefix = str(sim_cmd.get("filename_prefix") or "")
                    suffix = str(sim_cmd.get("filename_suffix") or "_prod")
                    cur_inv = in_inv
                    produced_any = False
                    for si, st in enumerate(steps):
                        cand = sim_out_dir / f"{prefix}{stem}{suffix}_s{si}.pdf"
                        if cand.is_file():
                            produced_any = True
                            next_inv = inventory_pdf_bytes(cand.read_bytes())
                            step_losses = diff_inventories(cur_inv, next_inv)
                            for sl in step_losses:
                                tagged = f"{in_path.name} [step {si + 1}:{st['type']}]: {sl}"
                                if tagged not in wf_losses:
                                    wf_losses.append(tagged)
                            cur_inv = next_inv
                    if produced_any:
                        step_after_invs.append(cur_inv)
                if not wf_losses and sim_res.get("logs"):
                    for entry in sim_res["logs"]:
                        if entry.get("status") == "error":
                            warnings.append(f"workflow_step_error ({entry.get('file')}): {entry.get('error')}")
                after_agg = aggregate_inventories(step_after_invs) if step_after_invs else before_agg
                return wf_losses, {"before": before_agg, "after": after_agg}, warnings, extra_meta

            # Single PDF output operations
            sim_out = tmp_dir / "preview_out.pdf"
            sim_cmd["output"] = str(sim_out)
            if operation in ("production_cleanup_apply", "production_cleanup_ocr"):
                if not sim_cmd.get("confirm_destructive"):
                    opts = sim_cmd.get("options") or {}
                    if opts.get("adaptiveBw") or sim_cmd.get("exclude_blank_pages") or opts.get("removeBorder") or opts.get("reduceBleedThrough"):
                        warnings.append("confirm_destructive_required_on_apply")
                sim_cmd["confirm_destructive"] = True
            if operation == "production_cleanup_ocr":
                # Keep preview deterministic and offline (measure cleanup losses without invoking OS OCR)
                sim_cmd["run_ocr"] = False

            sim_res = _dispatch(operation, sim_cmd)
            if operation == "production_assemble":
                if sim_res.get("emptyGroups"):
                    extra_meta["emptyGroups"] = sim_res["emptyGroups"]
                if sim_res.get("zeroPageDocuments"):
                    extra_meta["zeroPageDocuments"] = sim_res["zeroPageDocuments"]
                for w in (sim_res.get("warnings") or []):
                    warnings.append(str(w))

            if operation == "production_portfolio_create":
                item_count = int(sim_res.get("itemCount", 0))
                expected_count = len(sim_cmd.get("items") or sim_cmd.get("files") or [])
                losses = []
                if item_count < expected_count:
                    losses.append(f"portfolio_items_lost: {expected_count} -> {item_count}")
                after_inv = inventory_pdf_bytes(sim_out.read_bytes()) if sim_out.is_file() else before_agg
                return losses, {"before": before_agg, "after": after_inv}, warnings, extra_meta

            if not sim_out.is_file():
                raise ProductionRefusal("PREVIEW_FAILED", f"Dry-run preview produced no output for {operation}.")
            after_inv = inventory_pdf_bytes(sim_out.read_bytes())
            losses = diff_inventories(before_agg, after_inv)
            return losses, {"before": before_agg, "after": after_inv}, warnings, extra_meta


def preview_production_operation(operation: str, command: dict[str, Any]) -> dict[str, Any]:
    """Validate every path, hash all inputs, execute real temp-file dry-run, and report exact losses."""
    inputs, filenames = _collect_inputs(operation, command)
    for fn in filenames:
        validate_safe_filename(fn, label="outputName/name")

    if operation == "production_workflow_run":
        wf_id = command.get("workflow_id") or command.get("workflow")
        if not isinstance(wf_id, str) or wf_id not in PREDEFINED_WORKFLOWS:
            raise ProductionRefusal("UNKNOWN_WORKFLOW", f"Unknown workflow: {wf_id!r}")

    input_hashes: dict[str, str] = {}
    before_invs: list[dict[str, Any]] = []
    input_files_resolved: list[Path] = []
    input_fps: list[dict[str, Any]] = []
    will_change: list[str] = []
    total_pages = 0
    any_signed = False
    skip_sig_refusal = operation in _READ_ONLY_ON_SIGNED_OPS

    for raw_p, kind in inputs:
        abs_raw = require_absolute_path(raw_p, label="Preview input")
        resolved = os.path.realpath(abs_raw)
        if kind == "pdf":
            data, digest = read_snapshot(abs_raw, operation=f"Preview {operation}")
            with open_pdf_bytes(data) as pdf:
                if not skip_sig_refusal:
                    refuse_if_signed(pdf, f"previewing {operation}")
                else:
                    from .common import detect_signatures
                    any_signed = any_signed or detect_signatures(pdf)["signed"]
                total_pages += len(pdf.pages)
            before_invs.append(inventory_pdf_bytes(data))
            input_hashes[resolved] = digest
            rp = Path(resolved)
            input_files_resolved.append(rp)
            input_fps.append(_file_fingerprint(rp, digest))
        else:
            _data, digest = read_authorized_file_bytes(abs_raw, is_pdf=False, operation=f"Preview {operation}")
            input_hashes[resolved] = digest

    if not input_hashes:
        raise ProductionRefusal("MISSING_SOURCE", f"{operation} requires at least one input file.")

    # Destination check (strictly refusing relative paths, symlinks, dangling links, collisions)
    output_file = command.get("output")
    output_dir = command.get("output_dir")
    destination = ""
    checkpoint_out: str | None = None
    if operation in _DIR_OUTPUT_OPS:
        if not isinstance(output_dir, str) or not output_dir.strip():
            raise ProductionRefusal("MISSING_OUTPUT", f"{operation} requires output_dir.")
        dest_dir = safe_output_dir(output_dir, create=False, allow_existing_symlink=False)
        destination = str(dest_dir)
        if operation == "production_bates_batch":
            # S11: preflight ALL output filenames upfront
            plan_bates_batch_outputs(list(command.get("documents") or []), dest_dir, create_dir=False)
        if operation == "production_workflow_run":
            wf_id = str(command.get("workflow_id") or command.get("workflow"))
            ckpt_file, _, _ = validate_and_load_checkpoint(
                command.get("checkpoint_path"),
                dest_dir,
                wf_id,
                input_files_resolved,
                input_fps,
                resume=bool(command.get("resume", False)),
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
    potential_losses, loss_inventory, warnings, extra_meta = _simulate_real_losses(
        operation,
        bound_cmd,
        input_hashes,
        before_invs,
        is_signed_input=any_signed and not skip_sig_refusal,
    )

    result: dict[str, Any] = {
        "operation": operation,
        "inputHashes": input_hashes,
        "destination": destination,
        "willChange": will_change,
        "potentialLosses": potential_losses,
        "lossInventory": loss_inventory,
        "warnings": warnings,
        "sourcePageCount": total_pages,
        "dryRun": True,
        **extra_meta,
    }
    if checkpoint_out:
        result["checkpointPath"] = checkpoint_out
    return result
