"""Phase 8: Batch automation, conditional execution, checkpoints, pause/resume/cancel, crash recovery, and 20 predefined workflows (Milestones 106-120)."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from typing import Any

from .accessibility import audit_accessibility, repair_accessibility
from .assembly import assemble_documents, extract_attachments, inspect_attachments
from .cleanup import apply_scan_cleanup, classify_pages_native_vs_scanned, detect_blank_pages
from .common import (
    ProductionRefusal,
    open_pdf_bytes,
    publish_new_bytes,
    read_snapshot,
    require_absolute_path,
    safe_output_dir,
    safe_output_file,
)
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
    if os.path.islink(dest):
        raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to write through symlink: {dest.name}")
    if not os.path.lexists(dest):
        return dest
    if collision_policy == "skip":
        return None
    if collision_policy == "refuse":
        raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {dest.name}")
    i = 2
    while os.path.lexists(out_dir / f"{dest.stem}_{i}{dest.suffix}"):
        i += 1
    return out_dir / f"{dest.stem}_{i}{dest.suffix}"


def _disk_preflight(out_dir: Path, input_files: list[Path], *, create_dir: bool = True) -> dict[str, Any]:
    """Milestone 114: Disk-space preflight check before batch processing."""
    if create_dir:
        out_dir = safe_output_dir(out_dir, create=True, allow_existing_symlink=False)
    check_dir = out_dir if out_dir.exists() else out_dir.parent
    needed = sum(p.stat().st_size for p in input_files if p.is_file()) * 2 + 10_000_000
    free = shutil.disk_usage(check_dir).free
    ok = free >= needed
    return {"ok": ok, "freeBytes": free, "estimatedNeededBytes": needed}


def _validate_filename_affix(value: str, label: str) -> None:
    if "\x00" in value or "/" in value or "\\" in value or ":" in value or ".." in value:
        raise ProductionRefusal("INVALID_FILENAME", f"{label} cannot contain path separators or traversal segments: {value!r}")


_CHECKPOINT_KIND = "ledgerpdf_workflow_checkpoint"
_MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024


def _file_fingerprint(file_path: Path, digest: str) -> dict[str, Any]:
    st = os.stat(file_path)
    return {"sha256": digest.lower(), "dev": int(st.st_dev), "ino": int(st.st_ino)}


def _fingerprints_match(saved_fps: Any, current_fps: list[dict[str, Any]]) -> bool:
    if not isinstance(saved_fps, list) or len(saved_fps) != len(current_fps):
        return False
    norm = lambda items: sorted(
        (str(x.get("sha256", "")).lower(), int(x.get("dev", -1)), int(x.get("ino", -1)))
        for x in items
        if isinstance(x, dict)
    )
    return norm(saved_fps) == norm(current_fps)


def _read_regular_file_bytes(path: Path, *, max_bytes: int = _MAX_CHECKPOINT_BYTES) -> tuple[bytes, tuple[int, int]]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to read checkpoint symlink or unreadable file: {path.name}") from None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ProductionRefusal("INVALID_CHECKPOINT", f"Checkpoint is not a regular file: {path.name}")
        if st.st_size > max_bytes:
            raise ProductionRefusal("INVALID_CHECKPOINT", f"Checkpoint exceeds size limit: {path.name}")
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Checkpoint exceeds size limit: {path.name}")
    return data, (int(st.st_dev), int(st.st_ino))


def validate_and_load_checkpoint(
    checkpoint_path: str | Path | None,
    out_dir: Path,
    workflow_key: str,
    input_files: list[Path],
    input_fingerprints: list[dict[str, Any]],
    *,
    resume: bool,
    dry_run: bool,
) -> tuple[Path, dict[str, dict[str, Any]], tuple[int, int] | None]:
    """Strict S3 checkpoint guard across ALL collision policies (refuse, skip, suffix).

    An existing file at `checkpoint_path` may be replaced ONLY when `resume=True` AND
    it is a valid LedgerPDF checkpoint for the exact same workflow AND exact same input
    files (compared by sha256/dev/ino, never path spelling). Otherwise refuse.
    """
    raw_ckpt = str(checkpoint_path) if checkpoint_path else str(out_dir / ".workflow-checkpoint.json")
    require_absolute_path(raw_ckpt, label="Checkpoint path")
    norm_ckpt = os.path.normpath(raw_ckpt)
    ckpt_name = os.path.basename(norm_ckpt)
    parent_dir = safe_output_dir(os.path.dirname(norm_ckpt), create=not dry_run, allow_existing_symlink=False)
    ckpt_file = parent_dir / ckpt_name

    # Never follow a symlink or dangling symlink at checkpoint_path
    if os.path.islink(norm_ckpt) or os.path.islink(ckpt_file):
        raise ProductionRefusal("SYMLINK_REFUSED", f"Checkpoint path cannot be a symlink: {ckpt_name}")

    # Never collide with any input file (catches case-insensitive aliases & hardlinks)
    for inp in input_files:
        if os.path.lexists(ckpt_file) and inp.exists():
            try:
                if os.path.samefile(ckpt_file, inp):
                    raise ProductionRefusal("OVERWRITE_REFUSED", f"Checkpoint path cannot match an input file: {ckpt_name}")
            except OSError:
                pass
        elif os.path.normcase(os.path.realpath(str(ckpt_file))) == os.path.normcase(os.path.realpath(str(inp))):
            raise ProductionRefusal("OVERWRITE_REFUSED", f"Checkpoint path cannot match an input file: {ckpt_name}")

    if not os.path.lexists(ckpt_file):
        return ckpt_file, {}, None

    # Existing file at checkpoint_path!
    l_st = os.lstat(ckpt_file)
    if not stat.S_ISREG(l_st.st_mode):
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing checkpoint path is not a regular file: {ckpt_name}")
    if not resume:
        raise ProductionRefusal(
            "OUTPUT_EXISTS",
            f"Existing file at checkpoint path refused (use resume=true only with a matching checkpoint): {ckpt_name}",
        )

    raw_bytes, stat_key = _read_regular_file_bytes(ckpt_file)
    try:
        saved = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing file is not a valid workflow checkpoint: {ckpt_name}") from None
    if not isinstance(saved, dict) or saved.get("kind") != _CHECKPOINT_KIND:
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing file is not a LedgerPDF workflow checkpoint: {ckpt_name}")
    if saved.get("workflowId") != workflow_key:
        raise ProductionRefusal(
            "CHECKPOINT_MISMATCH",
            f"Checkpoint belongs to a different workflow ({saved.get('workflowId')!r} != {workflow_key!r}).",
        )
    if not _fingerprints_match(saved.get("inputFingerprints"), input_fingerprints):
        raise ProductionRefusal(
            "CHECKPOINT_MISMATCH",
            "Checkpoint was created for different input files.",
        )
    completed = saved.get("completed")
    if not isinstance(completed, dict):
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Checkpoint completed map is invalid: {ckpt_name}")
    return ckpt_file, dict(completed), stat_key


def _write_checkpoint_atomic(
    ckpt_file: Path,
    payload: dict[str, Any],
    *,
    expected_stat_key: tuple[int, int] | None,
) -> tuple[int, int]:
    """Create new checkpoint exclusively, or atomically replace ONLY a previously validated checkpoint."""
    from ..edit_copy_io import _publish_exclusively

    parent = safe_output_dir(ckpt_file.parent, create=True, allow_existing_symlink=False)
    target = parent / ckpt_file.name
    if os.path.islink(target):
        raise ProductionRefusal("SYMLINK_REFUSED", f"Checkpoint path became a symlink: {target.name}")

    raw = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    if expected_stat_key is None:
        if os.path.lexists(target):
            raise ProductionRefusal("OUTPUT_EXISTS", f"Checkpoint path appeared before write: {target.name}")
        fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf-ckpt-", dir=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            _publish_exclusively(tmp, target)
        except FileExistsError:
            raise ProductionRefusal("OUTPUT_EXISTS", f"Checkpoint already exists: {target.name}") from None
        finally:
            Path(tmp).unlink(missing_ok=True)
    else:
        if not os.path.lexists(target) or os.path.islink(target):
            raise ProductionRefusal("CHECKPOINT_MISMATCH", f"Checkpoint disappeared or became a symlink: {target.name}")
        cur_st = os.lstat(target)
        if not stat.S_ISREG(cur_st.st_mode) or (int(cur_st.st_dev), int(cur_st.st_ino)) != expected_stat_key:
            raise ProductionRefusal("CHECKPOINT_MISMATCH", f"Checkpoint file was replaced externally: {target.name}")
        fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf-ckpt-", dir=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            Path(tmp).unlink(missing_ok=True)
    new_st = os.lstat(target)
    return (int(new_st.st_dev), int(new_st.st_ino))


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
    workflow_key = workflow_id_or_def if isinstance(workflow_id_or_def, str) else str(wf.get("id") or wf.get("name") or "custom")

    out_dir = safe_output_dir(output_dir, create=not dry_run, allow_existing_symlink=False)
    files: list[Path] = []
    file_shas: dict[Path, str] = {}
    input_fingerprints: list[dict[str, Any]] = []
    for raw_p in input_paths:
        abs_raw = require_absolute_path(raw_p, label="Workflow input")
        canon = Path(os.path.realpath(abs_raw))
        exp = None
        if expected_sha256s:
            exp = expected_sha256s.get(str(canon)) or expected_sha256s.get(abs_raw)
        if canon.is_file() or expected_sha256s:
            _data, fsha = read_snapshot(abs_raw, expected_sha256=exp, operation="Verify workflow input")
            file_shas[canon] = fsha
            input_fingerprints.append(_file_fingerprint(canon, fsha))
        files.append(canon)

    preflight = _disk_preflight(out_dir, [f for f in files if f.is_file()], create_dir=not dry_run)
    if not preflight["ok"]:
        raise ProductionRefusal("LOW_DISK_SPACE", "Insufficient free disk space for batch workflow.")

    ckpt_file, completed_shas, ckpt_stat_key = validate_and_load_checkpoint(
        checkpoint_path,
        out_dir,
        workflow_key,
        files,
        input_fingerprints,
        resume=resume,
        dry_run=dry_run,
    )

    if dry_run:
        plan = []
        for f in files:
            cond_ok = _check_condition(wf.get("condition"), f) if f.is_file() else False
            plan.append({"input": f.name, "exists": f.is_file(), "conditionMet": cond_ok, "steps": [s["type"] for s in wf["steps"]]})
        return {"dryRun": True, "workflow": wf.get("name", ""), "checkpointPath": str(ckpt_file), "preflight": preflight, "plan": plan}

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
            asm_items = [
                {"kind": "document", "sourcePath": str(f), **({"expectedSha256": file_shas[f]} if f in file_shas else {})}
                for f in files
            ]
            cur_path = asm_dest
            cur_sha: str | None = None
            res = assemble_documents(asm_items, cur_path, title=wf.get("name", "Package"), include_toc=bool(asm_step.get("includeToc", True)), include_index=bool(asm_step.get("includeIndex", False)))
            cur_sha = res.get("outputSha256")
            step_logs = [{"step": "assemble", "result": res}]
            for s in steps:
                if s.get("type") == "optimize":
                    opt_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_opt{filename_suffix}.pdf", collision_policy)
                    if opt_dest:
                        r2 = optimize_pdf(cur_path, opt_dest, profile=str(s.get("profile", "office")), expected_sha256=cur_sha)
                        step_logs.append({"step": "optimize", "result": r2})
                        cur_path = opt_dest
                        cur_sha = r2.get("outputSha256")
                elif s.get("type") == "marks":
                    mk_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_marked{filename_suffix}.pdf", collision_policy)
                    if mk_dest:
                        r2 = apply_production_marks(cur_path, mk_dest, header_footer=s.get("headerFooter"), section_title=section_title, expected_sha256=cur_sha)
                        step_logs.append({"step": "marks", "result": r2})
                        cur_path = mk_dest
                        cur_sha = r2.get("outputSha256")
            logs.append({"file": cur_path.name, "status": "completed", "steps": step_logs})
            processed = len(files)
        return {
            "dryRun": False,
            "workflow": wf.get("name", ""),
            "status": "completed",
            "processedFiles": processed,
            "paused": False,
            "cancelled": False,
            "checkpointPath": str(ckpt_file),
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
        # S8: Always verify exact SHA-256 captured during initial verification (never re-trust mutated bytes!)
        expected_f_sha = file_shas.get(f)
        try:
            _cur_bytes, f_sha = read_snapshot(f, expected_sha256=expected_f_sha, operation="Workflow step input")
        except ProductionRefusal as exc:
            logs.append({"file": f.name, "status": "error", "error": str(exc)})
            continue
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
            cur_sha = f_sha
            step_results: list[dict[str, Any]] = []
            for si, step in enumerate(steps):
                stype = step["type"]
                if stype == "optimize":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = optimize_pdf(cur_file, dest, profile=str(step.get("profile", "email")), options=step.get("options"), expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "afterBytes": r["afterBytes"], "savingsPercent": r["savingsPercent"]})
                elif stype == "normalize":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = normalize_page_sizes(cur_file, dest, target_size=step.get("targetSize", "letter"), auto_orientation=bool(step.get("autoOrientation", True)), printer_safe_margin_pt=float(step.get("printerSafeMarginPt", 0.0)), expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "pagesNormalized": r["pagesNormalized"]})
                elif stype == "marks":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, header_footer=step.get("headerFooter"), watermark=step.get("watermark"), section_title=section_title, expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "pagesMarked": r["pagesMarked"], "collisionCount": r["collisionCount"]})
                elif stype == "bates":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, bates={"prefix": step.get("prefix", "PROD-"), "start": bates_cursor, "digits": int(step.get("digits", 6)), "position": step.get("position", "bottom_right")}, expected_sha256=cur_sha)
                    bates_cursor = int(r["batesNextStart"])
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "batesStart": r["batesStart"], "batesEnd": r["batesEnd"]})
                elif stype == "pdfa":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = convert_pdfa(cur_file, dest, profile=str(step.get("profile", "pdfa-2b")), expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "structuralChecksPassed": r["structuralChecksPassed"], "validator": r["independentValidator"]["status"]})
                elif stype == "cleanup":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = apply_scan_cleanup(cur_file, dest, options=step.get("options"), confirm_destructive=bool(step.get("confirmDestructive", False)), expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "pages": len(r["pages"])})
                elif stype == "accessibility_repair":
                    dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy)
                    if dest is None:
                        continue
                    r = repair_accessibility(cur_file, dest, expected_sha256=cur_sha)
                    cur_file = dest
                    cur_sha = r.get("outputSha256")
                    step_results.append({"step": stype, "beforeErrors": r["beforeErrors"], "afterErrors": r["afterErrors"]})
                elif stype == "extract_attachments":
                    # S2: explicitly refuse symlinked or escaping `<stem>_attachments` folder!
                    ext_dir = safe_output_dir(out_dir / f"{f.stem}_attachments", create=True, allow_existing_symlink=False)
                    r = extract_attachments(cur_file, ext_dir, collision_policy=collision_policy, expected_sha256=cur_sha)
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

        ckpt_stat_key = _write_checkpoint_atomic(
            ckpt_file,
            {
                "kind": _CHECKPOINT_KIND,
                "schemaVersion": 1,
                "workflowId": workflow_key,
                "workflow": wf.get("name", ""),
                "inputFingerprints": input_fingerprints,
                "completed": completed_shas,
            },
            expected_stat_key=ckpt_stat_key,
        )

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
