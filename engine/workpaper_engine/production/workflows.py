"""Phase 8: Batch automation, conditional execution, checkpoints, pause/resume/cancel, crash recovery, and 20 predefined workflows (Milestones 106-120)."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
from typing import Any

import pikepdf

from .accessibility import audit_accessibility, repair_accessibility
from .assembly import assemble_documents, extract_attachments, inspect_attachments
from .cleanup import (
    apply_scan_cleanup,
    classify_pages_native_vs_scanned,
    cleanup_and_ocr_with_provenance,
    detect_blank_pages,
)
from .common import (
    ProductionRefusal,
    open_pdf_bytes,
    publish_new_bytes,
    publish_output_pdf,
    read_snapshot,
    refuse_if_signed,
    require_absolute_path,
    safe_output_dir,
    safe_output_file,
    save_pdf_bytes,
)
from .marks_bates import apply_bates_batch, apply_production_marks
from .optimizer import analyze_space_usage, optimize_pdf
from .page_production import crop_pages_batch, deskew_scanned_pages, inspect_page_boxes, normalize_page_sizes
from .standards import convert_pdfa, inspect_standards, run_preflight_profile

SUPPORTED_STEP_TYPES = frozenset({
    "optimize",
    "normalize",
    "marks",
    "bates",
    "pdfa",
    "cleanup",
    "cleanup_ocr",
    "deskew",
    "preflight",
    "accessibility_repair",
    "a11y_review_queue",
    "extract_attachments",
    "split_blank_packets",
    "assemble",
    "space_audit",
    "classify",
    "detect_blanks",
    "inventory",
    "standards_report",
    "qc_report",
})

# Milestone 120: 20 genuinely functional predefined workflows (B15: names match actual steps!)
PREDEFINED_WORKFLOWS: dict[str, dict[str, Any]] = {
    "prepare-tax-returns-archival": {
        "name": "Prepare tax returns for archival",
        "description": "Preflight against PDF/A-2b rules, optimize losslessly, and export PDF/A-2b.",
        "steps": [
            {"type": "preflight", "profile": "pdfa-2b"},
            {"type": "optimize", "profile": "archive"},
            {"type": "pdfa", "profile": "pdfa-2b"},
        ],
    },
    "optimize-financial-statements-email": {
        "name": "Optimize financial statements for email",
        "description": "Deduplicate images/fonts and downsample to Email profile while preserving text.",
        "steps": [{"type": "optimize", "profile": "email"}],
    },
    "create-searchable-client-package": {
        "name": "Create searchable client-document packages",
        "description": "Classify pages, run local OCR on image-only scans, and normalize to Letter.",
        "steps": [
            {"type": "classify"},
            {"type": "cleanup_ocr", "options": {"normalizeBackground": True}},
            {"type": "normalize", "targetSize": "letter"},
        ],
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
        "steps": [{"type": "marks", "headerFooter": {"header": {"left": "{section}", "right": "{date}"}, "footer": {"right": "Page {page} of {total}"}}}],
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
        "description": "Deskew and gently normalize background on scanned pages without speckle or destructive edits.",
        "condition": "if_scanned",
        "steps": [
            {"type": "deskew"},
            {"type": "cleanup", "options": {"normalizeBackground": True, "reduceSpeckle": False, "removeBorder": False}, "confirmDestructive": False},
        ],
    },
    "prepare-board-meeting-packets": {
        "name": "Prepare board meeting packets",
        "description": "Assemble with section dividers, TOC, and clean Office optimization.",
        "steps": [{"type": "assemble", "includeToc": True, "includeIndex": True, "addDividers": True}, {"type": "optimize", "profile": "office"}],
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
        "description": "Audit documents and write a structured accessibility review queue JSON report.",
        "steps": [{"type": "a11y_review_queue"}],
    },
    "identify-oversized-resources": {
        "name": "Identify oversized document resources",
        "description": "Analyze per-page storage, duplicate images, duplicate fonts, and orphans.",
        "steps": [{"type": "space_audit"}],
    },
    "separate-blank-delimited-packets": {
        "name": "Separate blank-page-delimited packets",
        "description": "Detect blank separator pages, split into separate packet PDFs, and emit boundaries report.",
        "steps": [{"type": "split_blank_packets"}],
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


def default_checkpoint_path(out_dir: Path, workflow_key: str, input_fingerprints: list[dict[str, Any]]) -> Path:
    """E1: Derive a default checkpoint filename from workflow id and sorted input fingerprints."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", workflow_key).strip("_")[:36] or "wf"
    norm_fps = sorted(
        (str(x.get("sha256", "")).lower(), int(x.get("dev", -1)), int(x.get("ino", -1)))
        for x in input_fingerprints
        if isinstance(x, dict)
    )
    job_hash = sha256(json.dumps(norm_fps, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return out_dir / f".workflow-checkpoint-{slug}-{job_hash}.json"


def inspect_job_checkpoint(
    out_dir: Path,
    workflow_key: str,
    input_fingerprints: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """E1/T11: Return metadata for an existing default checkpoint, flagging damaged ones for Start over."""
    ckpt = default_checkpoint_path(out_dir, workflow_key, input_fingerprints)
    if not os.path.lexists(ckpt) or os.path.islink(ckpt):
        return None
    try:
        raw_bytes, _ = _read_regular_file_bytes(ckpt)
        saved = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        return {
            "path": str(ckpt),
            "corrupt": True,
            "completedCount": 0,
            "totalInputs": len(input_fingerprints),
            "error": "Checkpoint file is damaged and cannot be resumed; choose Start over to reset it.",
        }
    if (
        not isinstance(saved, dict)
        or saved.get("kind") != _CHECKPOINT_KIND
        or saved.get("workflowId") != workflow_key
        or not _fingerprints_match(saved.get("inputFingerprints"), input_fingerprints)
        or not isinstance(saved.get("completed"), dict)
    ):
        return {
            "path": str(ckpt),
            "corrupt": True,
            "completedCount": 0,
            "totalInputs": len(input_fingerprints),
            "error": "Checkpoint file is damaged or invalid; choose Start over to reset it.",
        }
    return {
        "path": str(ckpt),
        "completedCount": len(saved["completed"]),
        "totalInputs": len(input_fingerprints),
    }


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
    start_over: bool = False,
    dry_run: bool,
) -> tuple[Path, dict[str, dict[str, Any]], tuple[int, int] | None, dict[str, Any]]:
    """Strict S3/E1 checkpoint guard across ALL collision policies (refuse, skip, suffix).

    An existing file at `checkpoint_path` may be replaced ONLY when (`resume=True` OR
    `start_over=True`) AND it is a valid LedgerPDF checkpoint for the exact same workflow
    AND exact same input files (compared by sha256/dev/ino, never path spelling).
    Caller-named existing non-checkpoint or mismatched files are always refused.
    """
    raw_ckpt = (
        str(checkpoint_path)
        if checkpoint_path
        else str(default_checkpoint_path(out_dir, workflow_key, input_fingerprints))
    )
    require_absolute_path(raw_ckpt, label="Checkpoint path")
    norm_ckpt = os.path.normpath(raw_ckpt)
    ckpt_name = os.path.basename(norm_ckpt)
    parent_dir = safe_output_dir(os.path.dirname(norm_ckpt), create=not dry_run, allow_existing_symlink=True)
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
        return ckpt_file, {}, None, {}

    # Existing file at checkpoint_path!
    l_st = os.lstat(ckpt_file)
    if not stat.S_ISREG(l_st.st_mode):
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing checkpoint path is not a regular file: {ckpt_name}")
    if not resume and not start_over:
        raise ProductionRefusal(
            "OUTPUT_EXISTS",
            f"Existing file at checkpoint path refused (use resume=true or start_over=true with a matching checkpoint): {ckpt_name}",
        )

    raw_bytes, stat_key = _read_regular_file_bytes(ckpt_file)
    is_default_ckpt = checkpoint_path is None
    try:
        saved = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        if start_over and is_default_ckpt:
            return ckpt_file, {}, stat_key, {}
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing file is not a valid workflow checkpoint: {ckpt_name}") from None
    if not isinstance(saved, dict) or saved.get("kind") != _CHECKPOINT_KIND:
        if start_over and is_default_ckpt:
            return ckpt_file, {}, stat_key, {}
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Existing file is not a LedgerPDF workflow checkpoint: {ckpt_name}")
    if saved.get("workflowId") != workflow_key:
        if start_over and is_default_ckpt:
            return ckpt_file, {}, stat_key, {}
        raise ProductionRefusal(
            "CHECKPOINT_MISMATCH",
            f"Checkpoint belongs to a different workflow ({saved.get('workflowId')!r} != {workflow_key!r}).",
        )
    if not _fingerprints_match(saved.get("inputFingerprints"), input_fingerprints):
        if start_over and is_default_ckpt:
            return ckpt_file, {}, stat_key, {}
        raise ProductionRefusal(
            "CHECKPOINT_MISMATCH",
            "Checkpoint was created for different input files.",
        )
    completed = saved.get("completed")
    if not isinstance(completed, dict):
        if start_over and is_default_ckpt:
            return ckpt_file, {}, stat_key, {}
        raise ProductionRefusal("INVALID_CHECKPOINT", f"Checkpoint completed map is invalid: {ckpt_name}")
    if start_over:
        return ckpt_file, {}, stat_key, {}
    return ckpt_file, dict(completed), stat_key, saved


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


def _verify_completed_outputs_intact(prev_record: Any) -> bool:
    """T7: Verify every recorded output path still exists as a regular file with matching SHA-256."""
    if not isinstance(prev_record, dict):
        return False
    out_hashes = prev_record.get("outputHashes")
    if not isinstance(out_hashes, dict):
        return False
    for out_path_str, expected_hash in out_hashes.items():
        if not isinstance(out_path_str, str) or not isinstance(expected_hash, str):
            return False
        p = Path(out_path_str)
        if not p.exists() or os.path.islink(p) or not p.is_file():
            return False
        try:
            actual_hash = sha256(p.read_bytes()).hexdigest().lower()
        except OSError:
            return False
        if actual_hash != expected_hash.lower():
            return False
    return True


def _preflight_workflow_refuse_outputs(
    out_dir: Path,
    files: list[Path],
    steps: list[dict[str, Any]],
    *,
    has_assemble: bool,
    filename_prefix: str,
    filename_suffix: str,
    completed_shas: dict[str, dict[str, Any]] | None = None,
    file_shas: dict[Path, str] | None = None,
    resume: bool = False,
) -> None:
    """E6/T6: Under collision_policy='refuse', check EVERY planned output & attachment name before writing file 1."""
    planned: set[str] = set()

    def _check(name: str, base_dir: Path = out_dir, *, key_prefix: str = "") -> None:
        dest = base_dir / name
        if os.path.islink(dest):
            raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to write through symlink: {name}")
        if os.path.lexists(dest):
            raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {name}")
        fold = f"{key_prefix}{os.path.normcase(name)}"
        if fold in planned:
            raise ProductionRefusal("DUPLICATE_OUTPUT_NAME", f"Duplicate planned workflow output name: {name}")
        planned.add(fold)

    if has_assemble:
        _check(f"{filename_prefix}assembled{filename_suffix}.pdf")
        for s in steps:
            if s.get("type") == "optimize":
                _check(f"{filename_prefix}assembled_opt{filename_suffix}.pdf")
            elif s.get("type") == "marks":
                _check(f"{filename_prefix}assembled_marked{filename_suffix}.pdf")
        return

    # Y2: Under collision_policy='refuse', check bates_manifest.json before writing file 1.
    if files and any(s.get("type") == "bates" for s in steps):
        _check(f"{filename_prefix}bates_manifest.json")

    report_types = ("space_audit", "classify", "detect_blanks", "inventory", "standards_report", "qc_report", "preflight", "a11y_review_queue", "split_blank_packets")
    pdf_types = ("optimize", "normalize", "marks", "bates", "pdfa", "cleanup", "cleanup_ocr", "deskew", "accessibility_repair")
    for f in files:
        if resume and completed_shas and file_shas and f in file_shas:
            ckpt_key = f"{f.resolve()}::{file_shas[f]}"
            if ckpt_key in completed_shas and _verify_completed_outputs_intact(completed_shas[ckpt_key]):
                continue
        for si, step in enumerate(steps):
            stype = step["type"]
            if stype in pdf_types:
                _check(f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf")
            elif stype in report_types:
                _check(f"{filename_prefix}{f.stem}_{stype}.json")
            elif stype == "extract_attachments" and f.is_file():
                ext_dir = out_dir / f"{f.stem}_attachments"
                if os.path.islink(ext_dir):
                    raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to write through symlink: {ext_dir.name}")
                try:
                    raw_bytes, _ = read_snapshot(f, operation="Preflight attachment extraction")
                    with open_pdf_bytes(raw_bytes) as pdf:
                        for raw_name in pdf.attachments.keys():
                            safe_name = Path(str(raw_name)).name
                            if not safe_name or safe_name in (".", ".."):
                                continue
                            _check(safe_name, base_dir=ext_dir, key_prefix=f"att:{os.path.normcase(ext_dir.name)}/")
                except ProductionRefusal as exc:
                    if exc.code in ("OUTPUT_EXISTS", "SYMLINK_REFUSED", "DUPLICATE_OUTPUT_NAME", "ATTACHMENT_COLLISION"):
                        raise
                except Exception:
                    # T5: Unreadable/corrupt PDF becomes a per-file error during execution, not a batch-blocking preflight error.
                    continue


def _compute_run_status(
    logs: list[dict[str, Any]],
    *,
    paused: bool,
    cancelled: bool,
) -> tuple[str, list[str], list[str], int, int]:
    """R2/W1/W3: Unified status wording: 'paused', 'nothing to do', 'done', 'partly done', or 'failed'."""
    failed_files: list[str] = []
    written_files: list[str] = []
    succeeded = 0
    resumed_cnt = 0
    for entry in logs:
        st = entry.get("status")
        if st == "error":
            failed_files.append(str(entry.get("file", "unknown")))
        elif st == "resumed_skipped":
            succeeded += 1
            resumed_cnt += 1
        elif st in ("completed", "skipped_condition"):
            succeeded += 1
        for of in (entry.get("outputFiles") or []):
            op = of.get("outputPath")
            if op:
                written_files.append(str(op))
    failed_count = len(failed_files)
    if paused and failed_count == 0:
        run_status = "paused"
    elif failed_count == 0 and not paused and not cancelled:
        if len(written_files) == 0 and resumed_cnt == 0:
            run_status = "nothing to do"
        else:
            run_status = "done"
    elif succeeded > 0:
        run_status = "partly done"
    else:
        run_status = "failed"
    return run_status, failed_files, written_files, succeeded, failed_count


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
    start_over: bool = False,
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
    raw_steps = list(wf.get("steps") or [])
    if not raw_steps:
        raise ProductionRefusal("UNKNOWN_WORKFLOW_STEP", "Workflow must contain at least one step.")
    for st_chk in raw_steps:
        stype_chk = st_chk.get("type") if isinstance(st_chk, dict) else None
        if not isinstance(stype_chk, str) or stype_chk not in SUPPORTED_STEP_TYPES:
            raise ProductionRefusal("UNKNOWN_WORKFLOW_STEP", f"Unsupported workflow step type: {stype_chk!r}")

    # R6: resolve output_dir symlink in full and allow when target is inside approved roots
    out_dir = safe_output_dir(output_dir, create=not dry_run, allow_existing_symlink=True)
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

    ckpt_file, completed_shas, ckpt_stat_key, saved_ckpt_meta = validate_and_load_checkpoint(
        checkpoint_path,
        out_dir,
        workflow_key,
        files,
        input_fingerprints,
        resume=resume,
        start_over=start_over,
        dry_run=dry_run,
    )

    if dry_run:
        plan = []
        for f in files:
            cond_ok = _check_condition(wf.get("condition"), f) if f.is_file() else False
            plan.append({"input": f.name, "sourcePath": str(f), "exists": f.is_file(), "conditionMet": cond_ok, "steps": [s["type"] for s in wf["steps"]]})
        return {"dryRun": True, "workflow": wf.get("name", ""), "runStatus": "done", "checkpointPath": str(ckpt_file), "preflight": preflight, "plan": plan}

    steps = list(wf["steps"])
    has_assemble = any(s.get("type") == "assemble" for s in steps)
    workflow_options = {
        "filename_prefix": filename_prefix,
        "filename_suffix": filename_suffix,
        "collision_policy": collision_policy,
        "section_title": section_title,
        "steps": steps,
    }
    if resume and isinstance(saved_ckpt_meta, dict) and "workflowOptions" in saved_ckpt_meta:
        saved_opts = saved_ckpt_meta.get("workflowOptions")
        if json.dumps(saved_opts, sort_keys=True) != json.dumps(workflow_options, sort_keys=True):
            raise ProductionRefusal(
                "CHECKPOINT_OPTIONS_CHANGED",
                "Workflow options changed since the checkpoint was created; choose Start over or restore matching options.",
            )

    # E6/T6: preflight ALL planned output filenames & attachments BEFORE writing file 1 under collision_policy="refuse"
    if collision_policy == "refuse":
        _preflight_workflow_refuse_outputs(
            out_dir,
            files,
            steps,
            has_assemble=has_assemble,
            filename_prefix=filename_prefix,
            filename_suffix=filename_suffix,
            completed_shas=completed_shas,
            file_shas=file_shas,
            resume=resume,
        )

    logs: list[dict[str, Any]] = []
    processed = 0
    paused = False
    cancelled = False
    checkpoint_saved = False
    bates_cursor = int(saved_ckpt_meta.get("batesCursor", 1)) if resume and isinstance(saved_ckpt_meta, dict) else 1
    bates_manifest_docs: list[dict[str, Any]] = list(saved_ckpt_meta.get("batesManifestDocs") or []) if resume and isinstance(saved_ckpt_meta, dict) else []
    bates_manifest_path: str | None = None
    has_bates_step = any(s.get("type") == "bates" for s in steps)

    # Handle assemble workflows across all files as one unit (C9: honor cancel flag & clean intermediates)
    if has_assemble:
        if cancel_flag_path and Path(cancel_flag_path).exists():
            return {
                "dryRun": False,
                "workflow": wf.get("name", ""),
                "status": "cancelled",
                "runStatus": "failed",
                "failedFiles": [],
                "writtenFiles": [],
                "succeededCount": 0,
                "failedCount": 0,
                "processedFiles": 0,
                "paused": False,
                "cancelled": True,
                "checkpointPath": str(ckpt_file),
                "provenance": {},
                "preflight": preflight,
                "logs": [],
            }
        asm_step = next(s for s in steps if s.get("type") == "assemble")
        asm_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled{filename_suffix}.pdf", collision_policy)
        asm_provenance: dict[str, Any] = {}
        final_output_files: list[dict[str, Any]] = []
        created_asm_pdfs: list[Path] = []
        asm_cancelled = False
        try:
            if asm_dest is not None:
                add_dividers = bool(asm_step.get("addDividers", False))
                asm_items: list[dict[str, Any]] = []
                for f in files:
                    if add_dividers:
                        asm_items.append({"kind": "divider", "title": f.stem, "subtitle": section_title})
                    asm_items.append({"kind": "document", "sourcePath": str(f), **({"expectedSha256": file_shas[f]} if f in file_shas else {})})
                cur_path = asm_dest
                cur_sha: str | None = None
                res = assemble_documents(asm_items, cur_path, title=wf.get("name", "Package"), include_toc=bool(asm_step.get("includeToc", True)), include_index=bool(asm_step.get("includeIndex", False)))
                created_asm_pdfs.append(cur_path)
                cur_sha = res.get("outputSha256")
                asm_provenance = res.get("provenance") or {}
                step_logs = [{"step": "assemble", "result": res}]
                final_output_files = [{"step": "assemble", "stepIndex": 0, "outputPath": str(cur_path)}]
                for si_s, s in enumerate(steps):
                    if cancel_flag_path and Path(cancel_flag_path).exists():
                        asm_cancelled = True
                        for old_p in created_asm_pdfs:
                            old_p.unlink(missing_ok=True)
                        final_output_files = []
                        break
                    if s.get("type") == "optimize":
                        opt_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_opt{filename_suffix}.pdf", collision_policy)
                        if opt_dest:
                            r2 = optimize_pdf(cur_path, opt_dest, profile=str(s.get("profile", "office")), expected_sha256=cur_sha)
                            created_asm_pdfs.append(opt_dest)
                            prev_p = cur_path
                            cur_path = opt_dest
                            cur_sha = r2.get("outputSha256")
                            step_logs.append({"step": "optimize", "result": r2})
                            if prev_p != cur_path:
                                prev_p.unlink(missing_ok=True)
                            final_output_files = [{"step": "optimize", "stepIndex": si_s, "outputPath": str(cur_path)}]
                    elif s.get("type") == "marks":
                        mk_dest = _resolve_dest(out_dir, f"{filename_prefix}assembled_marked{filename_suffix}.pdf", collision_policy)
                        if mk_dest:
                            r2 = apply_production_marks(cur_path, mk_dest, header_footer=s.get("headerFooter"), section_title=section_title, expected_sha256=cur_sha)
                            created_asm_pdfs.append(mk_dest)
                            prev_p = cur_path
                            cur_path = mk_dest
                            cur_sha = r2.get("outputSha256")
                            step_logs.append({"step": "marks", "result": r2})
                            if prev_p != cur_path:
                                prev_p.unlink(missing_ok=True)
                            final_output_files = [{"step": "marks", "stepIndex": si_s, "outputPath": str(cur_path)}]
                if not asm_cancelled:
                    logs.append({"file": cur_path.name, "status": "completed", "steps": step_logs, "outputFiles": final_output_files})
                    processed = len(files)
        except Exception as exc:
            for old_p in created_asm_pdfs:
                old_p.unlink(missing_ok=True)
            logs.append({"file": "assembled", "status": "error", "error": str(exc), "outputFiles": []})
        except BaseException:
            # W3: Clean up unfinished assembly outputs on SIGTERM / SystemExit!
            for old_p in created_asm_pdfs:
                old_p.unlink(missing_ok=True)
            raise
        run_status, failed_files, written_files, succeeded_cnt, failed_cnt = _compute_run_status(logs, paused=False, cancelled=asm_cancelled)
        return {
            "dryRun": False,
            "workflow": wf.get("name", ""),
            "status": "cancelled" if asm_cancelled else ("completed" if run_status == "done" else run_status),
            "runStatus": run_status,
            "failedFiles": failed_files,
            "writtenFiles": written_files,
            "succeededCount": succeeded_cnt,
            "failedCount": failed_cnt,
            "processedFiles": processed,
            "totalJobFiles": len(files),
            "totalCompletedFiles": processed,
            "checkpointSaved": False,
            "paused": False,
            "cancelled": asm_cancelled,
            "checkpointPath": str(ckpt_file),
            "provenance": asm_provenance,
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
            logs.append({"file": f.name, "sourceIndex": idx, "sourcePath": str(f), "status": "error", "error": "MISSING_SOURCE"})
            continue
        # S8: Always verify exact SHA-256 captured during initial verification (never re-trust mutated bytes!)
        expected_f_sha = file_shas.get(f)
        try:
            _cur_bytes, f_sha = read_snapshot(f, expected_sha256=expected_f_sha, operation="Workflow step input")
        except ProductionRefusal as exc:
            logs.append({"file": f.name, "sourceIndex": idx, "sourcePath": str(f), "status": "error", "error": str(exc)})
            continue
        ckpt_key = f"{f.resolve()}::{f_sha}"
        if ckpt_key in completed_shas and _verify_completed_outputs_intact(completed_shas[ckpt_key]):
            logs.append({"file": f.name, "sourceIndex": idx, "sourcePath": str(f), "sourceSha256": f_sha, "status": "resumed_skipped", "previous": completed_shas[ckpt_key]})
            continue

        t0 = time.perf_counter()
        output_files: list[dict[str, Any]] = []
        created_file_paths: list[Path] = []
        last_pdf_dest: Path | None = None
        try:
            # T5: Condition check is inside per-file try so corrupt/encrypted files become per-file errors.
            if not _check_condition(wf.get("condition"), f):
                logs.append({"file": f.name, "sourceIndex": idx, "sourcePath": str(f), "sourceSha256": f_sha, "status": "skipped_condition", "condition": wf.get("condition"), "outputFiles": []})
                continue
            cur_file = f
            cur_sha = f_sha
            step_results: list[dict[str, Any]] = []

            def _record_pdf_step(dest_p: Path, st_name: str, st_idx: int, new_sha: str | None) -> None:
                nonlocal cur_file, cur_sha, last_pdf_dest
                created_file_paths.append(dest_p)
                if last_pdf_dest is not None and last_pdf_dest != dest_p:
                    # C9: Clean up intermediate _s0.pdf once next PDF step succeeds!
                    last_pdf_dest.unlink(missing_ok=True)
                    output_files[:] = [o for o in output_files if o.get("outputPath") != str(last_pdf_dest)]
                last_pdf_dest = dest_p
                cur_file = dest_p
                cur_sha = new_sha
                output_files.append({"step": st_name, "stepIndex": st_idx, "outputPath": str(dest_p)})

            for si, step in enumerate(steps):
                stype = step["type"]
                is_middle_step = si < len(steps) - 1
                def _skip_or_fail_middle(dest_opt: Path | None) -> Path | None:
                    if dest_opt is None and collision_policy == "skip" and is_middle_step:
                        raise ProductionRefusal(
                            "STEP_SKIPPED_COLLISION",
                            f"Middle step '{stype}' skipped due to existing output; refusing to produce a partial chain.",
                        )
                    return dest_opt
                def _skip_or_fail_required(dest_opt: Path | None) -> Path | None:
                    if dest_opt is None and collision_policy == "skip":
                        raise ProductionRefusal(
                            "STEP_SKIPPED_COLLISION",
                            f"Step '{stype}' skipped due to existing output under collision_policy='skip'; refusing to report done.",
                        )
                    return dest_opt
                if stype == "optimize":
                    dest = _skip_or_fail_middle(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = optimize_pdf(cur_file, dest, profile=str(step.get("profile", "email")), options=step.get("options"), expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "afterBytes": r["afterBytes"], "savingsPercent": r["savingsPercent"]})
                elif stype == "normalize":
                    dest = _skip_or_fail_middle(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = normalize_page_sizes(cur_file, dest, target_size=step.get("targetSize", "letter"), auto_orientation=bool(step.get("autoOrientation", True)), printer_safe_margin_pt=float(step.get("printerSafeMarginPt", 0.0)), expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "pagesNormalized": r["pagesNormalized"]})
                elif stype == "deskew":
                    dest = _skip_or_fail_middle(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = deskew_scanned_pages(cur_file, dest, expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "pagesDeskewed": len(r.get("pages") or [])})
                elif stype == "marks":
                    dest = _skip_or_fail_middle(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, header_footer=step.get("headerFooter"), watermark=step.get("watermark"), section_title=section_title, expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "pagesMarked": r["pagesMarked"], "collisionCount": r["collisionCount"]})
                elif stype == "bates":
                    dest = _skip_or_fail_required(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = apply_production_marks(cur_file, dest, bates={"prefix": step.get("prefix", "PROD-"), "start": bates_cursor, "digits": int(step.get("digits", 6)), "position": step.get("position", "bottom_right")}, expected_sha256=cur_sha)
                    bates_cursor = int(r["batesNextStart"])
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "batesStart": r["batesStart"], "batesEnd": r["batesEnd"]})
                    bates_manifest_docs.append({
                        "file": f.name,
                        "sourcePath": str(f),
                        "outputPath": str(dest),
                        "batesStart": r["batesStart"],
                        "batesEnd": r["batesEnd"],
                    })
                elif stype == "preflight":
                    pf_profile = str(step.get("profile", "pdfa-2b"))
                    pf_res = run_preflight_profile(cur_file, profile=pf_profile)
                    rep_dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}_preflight.json", collision_policy)
                    if rep_dest is not None:
                        published_rep = publish_new_bytes(rep_dest, json.dumps(pf_res, indent=2).encode("utf-8") + b"\n")
                        created_file_paths.append(Path(published_rep))
                        output_files.append({"step": stype, "stepIndex": si, "outputPath": str(published_rep)})
                    step_results.append({"step": stype, "passed": bool(pf_res.get("passedStructuralRules", False)), "errorCount": int(pf_res.get("errorCount", 0))})
                    if not pf_res.get("passedStructuralRules", False):
                        raise ProductionRefusal("PREFLIGHT_FAILED", f"Preflight profile '{pf_profile}' failed with {pf_res.get('errorCount', 0)} error(s).")
                elif stype == "pdfa":
                    dest = _skip_or_fail_required(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = convert_pdfa(cur_file, dest, profile=str(step.get("profile", "pdfa-2b")), expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "structuralChecksPassed": r["structuralChecksPassed"], "validator": r["independentValidator"]["status"]})
                elif stype == "cleanup":
                    dest = _skip_or_fail_required(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = apply_scan_cleanup(cur_file, dest, options=step.get("options"), confirm_destructive=bool(step.get("confirmDestructive", False)), expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "pages": len(r["pages"])})
                elif stype == "cleanup_ocr":
                    cls_chk = classify_pages_native_vs_scanned(cur_file)
                    has_scan_only = any(p["classification"] == "scanned_image" and int(p.get("nativeTextChars", 0) or 0) == 0 for p in cls_chk["pages"])
                    if has_scan_only:
                        dest = _skip_or_fail_required(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                        if dest is None:
                            continue
                        r = cleanup_and_ocr_with_provenance(
                            cur_file,
                            dest,
                            options=step.get("options"),
                            confirm_destructive=bool(step.get("confirmDestructive", False)),
                            run_ocr=True,
                            backend=str(step.get("backend", "auto")),
                            expected_sha256=cur_sha,
                        )
                        _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                        step_results.append({"step": stype, "ocrApplied": bool((r.get("provenance") or {}).get("ocrApplied"))})
                    else:
                        step_results.append({"step": stype, "ocrApplied": False, "skipped": "no_image_only_pages"})
                elif stype == "accessibility_repair":
                    dest = _skip_or_fail_required(_resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_s{si}.pdf", collision_policy))
                    if dest is None:
                        continue
                    r = repair_accessibility(cur_file, dest, expected_sha256=cur_sha)
                    _record_pdf_step(dest, stype, si, r.get("outputSha256"))
                    step_results.append({"step": stype, "beforeErrors": r["beforeErrors"], "afterErrors": r["afterErrors"]})
                elif stype == "a11y_review_queue":
                    audit = audit_accessibility(cur_file)
                    queue_payload = {
                        "file": f.name,
                        "sha256": cur_sha,
                        "isTagged": audit["isTagged"],
                        "errorCount": audit["errorCount"],
                        "warningCount": audit["warningCount"],
                        "issues": audit["findings"],
                    }
                    rep_dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}_a11y_review_queue.json", collision_policy)
                    if rep_dest is not None:
                        published_rep = publish_new_bytes(rep_dest, json.dumps(queue_payload, indent=2).encode("utf-8") + b"\n")
                        created_file_paths.append(Path(published_rep))
                        output_files.append({"step": stype, "stepIndex": si, "outputPath": str(published_rep)})
                    step_results.append({"step": stype, "issueCount": len(audit["findings"]), "reportPath": str(rep_dest) if rep_dest else None})
                elif stype == "split_blank_packets":
                    blanks_res = detect_blank_pages(cur_file)
                    blank_set = set(int(p) for p in blanks_res.get("blankPages", []))
                    packets: list[list[int]] = []
                    cur_pkt: list[int] = []
                    total_pgs = len(blanks_res.get("pages") or [])
                    for pg_num in range(1, total_pgs + 1):
                        if pg_num in blank_set:
                            if cur_pkt:
                                packets.append(cur_pkt)
                                cur_pkt = []
                        else:
                            cur_pkt.append(pg_num - 1)
                    if cur_pkt:
                        packets.append(cur_pkt)
                    pkt_paths: list[str] = []
                    cur_bytes, _ = read_snapshot(cur_file, expected_sha256=cur_sha, operation="Split blank-delimited packets")
                    with open_pdf_bytes(cur_bytes) as src_p:
                        refuse_if_signed(src_p, "split blank-delimited packets")
                        for pk_i, pk_indices in enumerate(packets, start=1):
                            pkt_dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}{filename_suffix}_packet_{pk_i:02d}.pdf", collision_policy)
                            if pkt_dest is None:
                                continue
                            p_pdf = pikepdf.new()
                            for pi in pk_indices:
                                p_pdf.pages.append(src_p.pages[pi])
                            pub_pkt = publish_output_pdf(pkt_dest, save_pdf_bytes(p_pdf), expected_source_path=cur_file, expected_source_sha256=cur_sha)
                            created_file_paths.append(Path(pub_pkt["outputPath"]))
                            output_files.append({"step": stype, "stepIndex": si, "outputPath": pub_pkt["outputPath"]})
                            pkt_paths.append(pub_pkt["outputPath"])
                    rep_dest = _resolve_dest(out_dir, f"{filename_prefix}{f.stem}_split_blank_packets.json", collision_policy)
                    if rep_dest is not None:
                        rep_payload = {"file": f.name, "sha256": cur_sha, "blanks": blanks_res, "packetCount": len(packets), "packetFiles": pkt_paths}
                        published_rep = publish_new_bytes(rep_dest, json.dumps(rep_payload, indent=2).encode("utf-8") + b"\n")
                        created_file_paths.append(Path(published_rep))
                        output_files.append({"step": stype, "stepIndex": si, "outputPath": str(published_rep)})
                    step_results.append({"step": stype, "packetCount": len(packets), "packetFiles": pkt_paths})
                elif stype == "extract_attachments":
                    # S2: explicitly refuse symlinked or escaping `<stem>_attachments` folder!
                    ext_dir = safe_output_dir(out_dir / f"{f.stem}_attachments", create=True, allow_existing_symlink=False)
                    r = extract_attachments(cur_file, ext_dir, collision_policy=collision_policy, expected_sha256=cur_sha)
                    for ef in (r.get("files") or []):
                        if ef.get("path"):
                            created_file_paths.append(Path(ef["path"]))
                            output_files.append({"step": stype, "stepIndex": si, "outputPath": str(ef["path"])})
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
                    created_file_paths.append(Path(published_rep))
                    output_files.append({"step": stype, "stepIndex": si, "outputPath": str(published_rep)})
                    step_results.append({"step": stype, "reportPath": published_rep})
                else:
                    raise ProductionRefusal("UNKNOWN_WORKFLOW_STEP", f"Unsupported workflow step type: {stype!r}")

            entry = {
                "file": f.name,
                "sourceIndex": idx,
                "sourcePath": str(f),
                "sourceSha256": f_sha,
                "status": "completed",
                "elapsedMs": round((time.perf_counter() - t0) * 1000, 1),
                "outputFiles": output_files,
                "steps": step_results,
            }
            output_hashes: dict[str, str] = {}
            for of in output_files:
                op = Path(str(of.get("outputPath", "")))
                if op.is_file() and not os.path.islink(op):
                    output_hashes[str(op)] = sha256(op.read_bytes()).hexdigest()
            logs.append(entry)
            completed_shas[ckpt_key] = {
                "file": f.name,
                "sha256": f_sha,
                "steps": step_results,
                "outputHashes": output_hashes,
            }
            processed += 1
        except Exception as exc:
            # B20: Roll back intermediate PDF/report files produced during this failed file's steps!
            for cp in created_file_paths:
                cp.unlink(missing_ok=True)
            logs.append({"file": f.name, "sourceIndex": idx, "sourcePath": str(f), "sourceSha256": f_sha, "status": "error", "error": str(exc), "outputFiles": []})
        except BaseException:
            # W3: On SIGTERM/SystemExit, roll back unfinished file outputs before exiting!
            for cp in created_file_paths:
                cp.unlink(missing_ok=True)
            raise

        ckpt_stat_key = _write_checkpoint_atomic(
            ckpt_file,
            {
                "kind": _CHECKPOINT_KIND,
                "schemaVersion": 1,
                "workflowId": workflow_key,
                "workflow": wf.get("name", ""),
                "workflowOptions": workflow_options,
                "inputFingerprints": input_fingerprints,
                "batesCursor": bates_cursor,
                "batesManifestDocs": bates_manifest_docs,
                "completed": completed_shas,
            },
            expected_stat_key=ckpt_stat_key,
        )
        checkpoint_saved = len(completed_shas) > 0

    # W4/Y2: Write ONE Bates range manifest when the Bates production workflow completes (not on pause/cancel).
    if has_bates_step and bates_manifest_docs and not paused and not cancelled:
        bm_dest = _resolve_dest(out_dir, f"{filename_prefix}bates_manifest.json", collision_policy)
        if bm_dest is not None:
            bm_payload = {"workflow": workflow_key, "nextStart": bates_cursor, "documents": bates_manifest_docs}
            bates_manifest_path = publish_new_bytes(bm_dest, json.dumps(bm_payload, indent=2).encode("utf-8") + b"\n")

    run_status, failed_files, written_files, succeeded_cnt, failed_cnt = _compute_run_status(logs, paused=paused, cancelled=cancelled)
    if bates_manifest_path and bates_manifest_path not in written_files:
        written_files.append(bates_manifest_path)

    # E1: Remove the run's own default checkpoint automatically after EVERY file succeeds!
    if checkpoint_path is None and run_status in ("done", "nothing to do") and not paused and not cancelled and ckpt_stat_key is not None:
        try:
            cur_st = os.lstat(ckpt_file)
            if not os.path.islink(ckpt_file) and (int(cur_st.st_dev), int(cur_st.st_ino)) == ckpt_stat_key:
                ckpt_file.unlink(missing_ok=True)
        except OSError:
            pass

    legacy_status = "cancelled" if cancelled else ("paused" if paused else ("completed" if run_status == "done" else run_status))
    out_res: dict[str, Any] = {
        "dryRun": False,
        "workflow": wf.get("name", ""),
        "status": legacy_status,
        "runStatus": run_status,
        "failedFiles": failed_files,
        "writtenFiles": written_files,
        "succeededCount": succeeded_cnt,
        "failedCount": failed_cnt,
        "processedFiles": processed,
        "totalJobFiles": len(files),
        "totalCompletedFiles": len(completed_shas),
        "checkpointSaved": checkpoint_saved,
        "paused": paused,
        "cancelled": cancelled,
        "checkpointPath": str(ckpt_file),
        "preflight": preflight,
        "logs": logs,
    }
    if bates_manifest_path:
        out_res["batesManifestPath"] = bates_manifest_path
    return out_res
