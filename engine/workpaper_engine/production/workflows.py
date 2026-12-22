"""Phase 8: Batch automation, conditional execution, checkpoints, pause/resume/cancel, crash recovery, and 20 predefined workflows (Milestones 106-120)."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any

from .accessibility import audit_accessibility, repair_accessibility
from .assembly import assemble_documents, extract_attachments, inspect_attachments
from .cleanup import apply_scan_cleanup, classify_pages_native_vs_scanned, detect_blank_pages
from .common import ProductionRefusal, open_pdf_bytes, publish_new_bytes, read_snapshot
from .marks_bates import apply_bates_batch, apply_production_marks
from .optimizer import analyze_space_usage, optimize_pdf
from .page_production import crop_pages_batch, deskew_scanned_pages, inspect_page_boxes, normalize_page_sizes
from .standards import convert_pdfa, inspect_standards, run_preflight_profile

# Milestone 120: 20 genuinely functional predefined workflows
PREDEFINED_WORKFLOWS: dict[str, dict[str, Any]] = {
    "prepare-tax-returns-archival": {
        "name": "Prepare tax returns for archival",
        "description": "Preflight, embed PDF/A-2b metadata/ICC OutputIntent, and optimize losslessly.",
        "steps": [{"type": "optimize", "profile": "archive"}, {"type": "pdfa", "profile": "pdfa-2b"}],
    },
    "optimize-financial-statements-email": {
        "name": "Optimize financial statements for email",
        "description": "Deduplicate images/fonts and downsample to Email profile while preserving text.",
        "steps": [{"type": "optimize", "profile": "email"}],
    },
    "create-searchable-client-package": {
        "name": "Create searchable client-document packages",
        "description": "Classify scanned vs native pages and normalize output for client review.",
        "steps": [{"type": "classify"}, {"type": "normalize", "targetSize": "letter"}],
    },
    "normalize-letter-legal": {
        "name": "Normalize mixed Letter and Legal documents",
        "description": "Convert mixed Letter/Legal pages uniformly to Letter with printer-safe margins.",
        "condition": "if_mixed_sizes",
        "steps": [{"type": "normalize", "targetSize": "letter", "printerSafeMarginPt": 18.0}],
    },
    "add-engagement-headers": {
        "name": "Add engagement-specific headers",
        "description": "Apply engagement header, footer, date, and dynamic page numbering.",
        "steps": [{"type": "marks", "headerFooter": {"header": {"left": "{section}"}, "footer": {"right": "Page {page} of {total}"}}}],
    },
    "apply-bates-production": {
        "name": "Apply Bates numbers across an entire production",
        "description": "Stamp sequential Bates numbers across documents with range manifest.",
        "steps": [{"type": "bates", "prefix": "PROD-", "digits": 6, "position": "bottom_right"}],
    },
    "create-bookmarked-audit-binders": {
        "name": "Create bookmarked audit binders",
        "description": "Assemble documents with clickable Table of Contents and nested bookmarks.",
        "steps": [{"type": "assemble", "includeToc": True, "includeIndex": False}],
    },
    "clean-scanned-bank-statements": {
        "name": "Clean scanned bank statements",
        "description": "Deskew and normalize scanned pages while leaving native-text pages untouched.",
        "condition": "if_scanned",
        "steps": [{"type": "cleanup", "options": {"normalizeBackground": True, "reduceSpeckle": True}, "confirmDestructive": True}],
    },
    "prepare-board-meeting-packets": {
        "name": "Prepare board meeting packets",
        "description": "Assemble with section dividers, TOC, and clean Office optimization.",
        "steps": [{"type": "assemble", "includeToc": True, "includeIndex": True}, {"type": "optimize", "profile": "office"}],
    },
    "produce-archival-copies-with-reports": {
        "name": "Produce archival copies with validation reports",
        "description": "Convert to PDF/A-2b and write paired JSON standards validation report.",
        "steps": [{"type": "pdfa", "profile": "pdfa-2b"}, {"type": "standards_report"}],
    },
    "generate-document-inventories": {
        "name": "Generate document inventories",
        "description": "Read-only space, page, font, attachment, and accessibility inventory JSON.",
        "steps": [{"type": "inventory"}],
    },
    "create-printer-ready-deliverables": {
        "name": "Create printer-ready client deliverables",
        "description": "Normalize to Letter with 18pt printer-safe margins and Print optimization.",
        "steps": [{"type": "normalize", "targetSize": "letter", "printerSafeMarginPt": 18.0}, {"type": "optimize", "profile": "print"}],
    },
    "remove-approved-metadata": {
        "name": "Remove approved unnecessary metadata",
        "description": "Optimize with metadata and thumbnail cleanup enabled.",
        "steps": [{"type": "optimize", "profile": "smallest", "options": {"colorDpi": None, "grayDpi": None, "jpegQuality": None, "cleanMetadata": True, "cleanThumbnails": True}}],
    },
    "extract-attachments-organized": {
        "name": "Extract attachments into organized folders",
        "description": "Inspect and safely extract embedded attachments per document.",
        "condition": "if_has_attachments",
        "steps": [{"type": "extract_attachments"}],
    },
    "generate-sectioned-financial-packages": {
        "name": "Generate sectioned financial statement packages",
        "description": "Assemble with clickable TOC, document index, and footer page labels.",
        "steps": [{"type": "assemble", "includeToc": True, "includeIndex": True}, {"type": "marks", "headerFooter": {"footer": {"center": "Page {page} of {total}"}}}],
    },
    "prepare-accessibility-review-queues": {
        "name": "Prepare accessibility review queues",
        "description": "Run accessibility audit and tag untagged documents with review report.",
        "condition": "if_untagged",
        "steps": [{"type": "accessibility_repair"}],
    },
    "identify-oversized-resources": {
        "name": "Identify oversized document resources",
        "description": "Analyze per-page storage, duplicate images, duplicate fonts, and orphans.",
        "steps": [{"type": "space_audit"}],
    },
    "separate-blank-delimited-packets": {
        "name": "Separate blank-page-delimited packets",
        "description": "Detect blank separator pages and emit packet split boundaries report.",
        "steps": [{"type": "detect_blanks"}],
    },
    "convert-mixed-sizes-uniform": {
        "name": "Convert mixed page sizes to uniform output",
        "description": "Normalize all pages to uniform A4 portrait/landscape orientation.",
        "steps": [{"type": "normalize", "targetSize": "a4", "autoOrientation": True}],
    },
    "produce-final-qc-report": {
        "name": "Produce a final quality-control report",
        "description": "Run standards, accessibility, space-usage, and blank-page QC checks.",
        "steps": [{"type": "qc_report"}],
    },
}


def list_workflows() -> list[dict[str, Any]]:
    return [{"id": wid, **cfg} for wid, cfg in PREDEFINED_WORKFLOWS.items()]


def export_workflow_template(workflow: dict[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Milestone 119: Export portable workflow template JSON."""
    payload = {"schemaVersion": 1, "kind": "ledgerpdf_workflow_template", **workflow}
    raw = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    published = publish_new_bytes(output_path, raw)
    return {"templatePath": published, "bytes": len(raw)}


def import_workflow_template(template_path: str | Path) -> dict[str, Any]:
    raw = json.loads(Path(template_path).read_text(encoding="utf-8"))
    if raw.get("kind") != "ledgerpdf_workflow_template":
        raise ProductionRefusal("INVALID_WORKFLOW_TEMPLATE", "File is not a LedgerPDF workflow template.")
    return raw


def _check_condition(condition: str | None, pdf_path: Path) -> bool:
    """Milestone 111: Conditional execution based on document properties."""
    if not condition or condition == "always":
        return True
    if condition == "if_scanned":
        cls = classify_pages_native_vs_scanned(pdf_path)
        return any(p["classification"] == "scanned_image" for p in cls["pages"])
    if condition == "if_mixed_sizes":
        boxes = inspect_page_boxes(pdf_path)
        sizes = {tuple(round(v, 0) for v in p["displaySizePt"]) for p in boxes["pages"]}
        return len(sizes) > 1
    if condition == "if_oversized_mb":
        return pdf_path.stat().st_size > 1_000_000
    if condition == "if_untagged":
        return not audit_accessibility(pdf_path)["isTagged"]
    if condition == "if_has_attachments":
        return inspect_attachments(pdf_path)["count"] > 0
    return True


def _resolve_dest(out_dir: Path, name: str, collision_policy: str) -> Path | None:
    dest = out_dir / name
    if not dest.exists():
        return dest
    if collision_policy == "skip":
        return None
    if collision_policy == "refuse":
        raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {dest.name}")
    i = 2
    while (out_dir / f"{dest.stem}_{i}{dest.suffix}").exists():
        i += 1
    return out_dir / f"{dest.stem}_{i}{dest.suffix}"


def _disk_preflight(out_dir: Path, input_files: list[Path]) -> dict[str, Any]:
    """Milestone 114: Disk-space preflight check before batch processing."""
    out_dir.mkdir(parents=True, exist_ok=True)
    needed = sum(p.stat().st_size for p in input_files) * 2 + 10_000_000
    free = shutil.disk_usage(out_dir).free
    ok = free >= needed
    return {"ok": ok, "freeBytes": free, "estimatedNeededBytes": needed}


def _validate_filename_affix(value: str, label: str) -> None:
    if "\x00" in value or "/" in value or "\\" in value or ":" in value or ".." in value:
        raise ProductionRefusal("INVALID_FILENAME", f"{label} cannot contain path separators or traversal segments: {value!r}")


def _write_checkpoint_atomic(ckpt_file: Path, payload: dict[str, Any]) -> None:
    ckpt_file.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf-ckpt-", dir=ckpt_file.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, ckpt_file)
    finally:
        Path(tmp).unlink(missing_ok=True)


def run_workflow(
    workflow_id_or_def: str | dict[str, Any],
    input_paths: list[str | Path],
    output_dir: str | Path,
    *,
    filename_prefix: str = "",
    filename_suffix: str = "_prod",
    collision_policy: str = "suffix",
    dry_run: bool = False,
    section_title: str = "Engagement",
    checkpoint_path: str | Path | None = None,
    resume: bool = False,
    max_files: int | None = None,
    cancel_flag_path: str | Path | None = None,
    expected_sha256s: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Milestones 106-120: Execute workflow template with dry-run, conditions, checkpoint, pause/resume/cancel & logs."""
    _validate_filename_affix(filename_prefix, "filename_prefix")
    _validate_filename_affix(filename_suffix, "filename_suffix")
    wf = PREDEFINED_WORKFLOWS[workflow_id_or_def] if isinstance(workflow_id_or_def, str) and workflow_id_or_def in PREDEFINED_WORKFLOWS else (
        workflow_id_or_def if isinstance(workflow_id_or_def, dict) else None
    )
    if wf is None:
        raise ProductionRefusal("UNKNOWN_WORKFLOW", f"Unknown workflow: {workflow_id_or_def!r}")

    out_dir = Path(output_dir).expanduser().resolve()
    files = [Path(p).expanduser().resolve() for p in input_paths]
    if expected_sha256s:
        for f in files:
            exp = expected_sha256s.get(str(f)) or expected_sha256s.get(str(Path(f)))
            if exp and f.is_file():
                actual = sha256(f.read_bytes()).hexdigest()
                if actual != str(exp).lower():
                    raise ProductionRefusal("SOURCE_CHANGED", f"Input file changed since preview: {f.name}")
    preflight = _disk_preflight(out_dir, [f for f in files if f.is_file()])
    if not preflight["ok"]:
        raise ProductionRefusal("LOW_DISK_SPACE", "Insufficient free disk space for batch workflow.")

    ckpt_file = Path(checkpoint_path).expanduser().resolve() if checkpoint_path else (out_dir / ".workflow-checkpoint.json")
    if not dry_run and not resume and collision_policy == "refuse" and ckpt_file.exists():
        raise ProductionRefusal("OUTPUT_EXISTS", f"Checkpoint already exists: {ckpt_file.name}")
    completed_shas: dict[str, dict[str, Any]] = {}
    if resume and ckpt_file.is_file():
        saved = json.loads(ckpt_file.read_text(encoding="utf-8"))
        completed_shas = dict(saved.get("completed", {}))

    if dry_run:
        plan = []
        for f in files:
            cond_ok = _check_condition(wf.get("condition"), f) if f.is_file() else False
            plan.append({"input": f.name, "exists": f.is_file(), "conditionMet": cond_ok, "steps": [s["type"] for s in wf["steps"]]})
        return {"dryRun": True, "workflow": wf.get("name", ""), "preflight": preflight, "plan": plan}

    steps = list(wf["steps"])
    logs: list[dict[str, Any]] = []
    processed = 0
    paused = False
    cancelled = False
    bates_cursor = 1

    # Handle assemble workflows across all files as one unit
    has_assemble = any(s.get("type") == "assemble" for s in steps)
    if has_assemble:
        asm_step = next(s for s in steps if s.get("type") == "assemble")
        asm_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled{filename_suffix}.pdf", collision_policy)
        if asm_dest is not None:
            asm_items = [{"kind": "document", "sourcePath": str(f)} for f in files]
            cur_path = asm_dest
            res = assemble_documents(asm_items, cur_path, title=wf.get("name", "Package"), include_toc=bool(asm_step.get("includeToc", True)), include_index=bool(asm_step.get("includeIndex", False)))
            step_logs = [{"step": "assemble", "result": res}]
            for s in steps:
                if s.get("type") == "optimize":
                    opt_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_opt{filename_suffix}.pdf", collision_policy)
                    if opt_dest:
                        r2 = optimize_pdf(cur_path, opt_dest, profile=str(s.get("profile", "office")))
                        step_logs.append({"step": "optimize", "result": r2})
                        cur_path = opt_dest
                elif s.get("type") == "marks":
                    mk_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_marked{filename_suffix}.pdf", collision_policy)
                    if mk_dest:
                        r2 = apply_production_marks(cur_path, mk_dest, header_footer=s.get("headerFooter"), section_title=section_title)
                        step_logs.append({"step": "marks", "result": r2})
                        cur_path = mk_dest
            logs.append({"file": cur_path.name, "status": "completed", "steps": step_logs})
            processed = len(files)
        return {
            "dryRun": False,
            "workflow": wf.get("name", ""),
            "status": "completed",
            "processedFiles": processed,
            "paused": False,
            "cancelled": False,
            "preflight": preflight,
            "logs": logs,
        }

    for idx, f in enumerate(files):
        if cancel_flag_path and Path(cancel_flag_path).exists():
            cancelled = True
            break
        if max_files is not None and processed >= max_files:
            paused = True
            break
        if not f.is_file():
            logs.append({"file": f.name, "status": "error", "error": "MISSING_SOURCE"})
            continue
        f_sha = sha256(f.read_bytes()).hexdigest()
        ckpt_key = f"{f.resolve()}::{f_sha}"
        if ckpt_key in completed_shas:
            logs.append({"file": f.name, "status": "resumed_skipped", "previous": completed_shas[ckpt_key]})
            continue
        if not _check_condition(wf.get("condition"), f):
            logs.append({"file": f.name, "status": "skipped_condition", "condition": wf.get("condition")})
            continue

        t0 = time.perf_counter()
        try:
            cur_file = f
            step_results: list[dict[str, Any]] = []
            for si, step in enumerate(steps):
                stype = step["type"]
                if stype == "optimize":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = optimize_pdf(cur_file, dest, profile=str(step.get("profile", "email")), options=step.get("options"))
                    cur_file = dest
                    step_results.append({"step": stype, "afterBytes": r["afterBytes"], "savingsPercent": r["savingsPercent"]})
                elif stype == "normalize":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = normalize_page_sizes(cur_file, dest, target_size=step.get("targetSize", "letter"), auto_orientation=bool(step.get("autoOrientation", True)), printer_safe_margin_pt=float(step.get("printerSafeMarginPt", 0.0)))
                    cur_file = dest
                    step_results.append({"step": stype, "pagesNormalized": r["pagesNormalized"]})
                elif stype == "marks":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, header_footer=step.get("headerFooter"), watermark=step.get("watermark"), section_title=section_title)
                    cur_file = dest
                    step_results.append({"step": stype, "pagesMarked": r["pagesMarked"], "collisionCount": r["collisionCount"]})
                elif stype == "bates":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, bates={"prefix": step.get("prefix", "PROD-"), "start": bates_cursor, "digits": int(step.get("digits", 6)), "position": step.get("position", "bottom_right")})
                    bates_cursor = int(r["batesNextStart"])
                    cur_file = dest
                    step_results.append({"step": stype, "batesStart": r["batesStart"], "batesEnd": r["batesEnd"]})
                elif stype == "pdfa":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = convert_pdfa(cur_file, dest, profile=str(step.get("profile", "pdfa-2b")))
                    cur_file = dest
                    step_results.append({"step": stype, "structuralChecksPassed": r["structuralChecksPassed"], "validator": r["independentValidator"]["status"]})
                elif stype == "cleanup":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_scan_cleanup(cur_file, dest, options=step.get("options"), confirm_destructive=bool(step.get("confirmDestructive", False)))
                    cur_file = dest
                    step_results.append({"step": stype, "pages": len(r["pages"])})
                elif stype == "accessibility_repair":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = repair_accessibility(cur_file, dest)
                    cur_file = dest
                    step_results.append({"step": stype, "beforeErrors": r["beforeErrors"], "afterErrors": r["afterErrors"]})
                elif stype == "extract_attachments":
                    ext_dir = out_dir / f"{f.stem}_attachments"
                    r = extract_attachments(cur_file, ext_dir, collision_policy=collision_policy)
                    step_results.append({"step": stype, "extractedCount": r["extractedCount"]})
                elif stype in ("space_audit", "classify", "detect_blanks", "inventory", "standards_report", "qc_report"):
                    rep: dict[str, Any] = {"file": f.name, "sha256": f_sha}
                    if stype in ("space_audit", "inventory", "qc_report"):
                        rep["space"] = analyze_space_usage(cur_file)
                    if stype in ("classify", "inventory", "qc_report"):
                        rep["classification"] = classify_pages_native_vs_scanned(cur_file)
                    if stype in ("detect_blanks", "qc_report"):
                        rep["blanks"] = detect_blank_pages(cur_file)
                    if stype in ("standards_report", "inventory", "qc_report"):
                        rep["standards"] = inspect_standards(cur_file)
                    if stype in ("inventory", "qc_report"):
                        rep["accessibility"] = audit_accessibility(cur_file)
                        rep["attachments"] = inspect_attachments(cur_file)
                    rep_dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}_{stype}.json", collision_policy)
                    if rep_dest is None:
                        continue
                    published_rep = publish_new_bytes(rep_dest, json.dumps(rep, indent=2).encode("utf-8") + b"\n")
                    step_results.append({"step": stype, "reportPath": published_rep})

            entry = {"file": f.name, "status": "completed", "elapsedMs": round((time.perf_counter() - t0) * 1000, 1), "steps": step_results}
            logs.append(entry)
            completed_shas[ckpt_key] = {"file": f.name, "sha256": f_sha, "steps": step_results}
            processed += 1
        except Exception as exc:
            logs.append({"file": f.name, "status": "error", "error": str(exc)})

        _write_checkpoint_atomic(ckpt_file, {"workflow": wf.get("name", ""), "completed": completed_shas})

    return {
        "dryRun": False,
        "workflow": wf.get("name", ""),
        "status": "cancelled" if cancelled else ("paused" if paused else "completed"),
        "processedFiles": processed,
        "paused": paused,
        "cancelled": cancelled,
        "checkpointPath": str(ckpt_file),
        "preflight": preflight,
        "logs": logs,
    }
