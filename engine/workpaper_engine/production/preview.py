"""Dry-run engine preview binding every input SHA-256, destination, changes, and potential losses (C1/C2/C10)."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
from typing import Any

import pikepdf

from .common import (
    ProductionRefusal,
    detect_form_widgets,
    has_embedded_session,
    open_pdf_bytes,
    read_snapshot,
    refuse_if_signed,
    validate_safe_filename,
)


def _hash_file(raw_path: str | Path, *, label: str) -> tuple[str, str]:
    p = Path(str(raw_path)).expanduser().resolve()
    if not p.is_file():
        raise ProductionRefusal("MISSING_SOURCE", f"{label} not found: {p.name}")
    return str(p), sha256(p.read_bytes()).hexdigest()


def _collect_inputs(operation: str, command: dict[str, Any]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return list of (raw_path, kind) and any plain filenames requiring traversal validation."""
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
            if isinstance(node.get("sourcePath"), str) and node["sourcePath"]:
                inputs.append((node["sourcePath"], "pdf"))
            if isinstance(node.get("items"), list):
                _walk_items(node["items"])

    if operation == "production_assemble":
        _walk_items(command.get("items"))

    if operation == "production_portfolio_create":
        for node in (command.get("items") or command.get("files") or []):
            if isinstance(node, dict) and isinstance(node.get("sourcePath"), str) and node["sourcePath"]:
                inputs.append((node["sourcePath"], "file"))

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


def preview_production_operation(operation: str, command: dict[str, Any]) -> dict[str, Any]:
    """Validate every input/output path, hash all inputs, refuse signed/corrupt PDFs, report changes & losses."""
    inputs, filenames = _collect_inputs(operation, command)
    for fn in filenames:
        validate_safe_filename(fn, label="outputName/name")

    input_hashes: dict[str, str] = {}
    will_change: list[str] = []
    potential_losses: list[str] = []
    total_pages = 0
    any_annotations = False
    any_widgets = False
    any_bookmarks = False
    any_attachments = False
    any_labels = False
    any_tags = False
    any_session = False

    for raw_p, kind in inputs:
        if kind == "pdf":
            resolved = str(Path(raw_p).expanduser().resolve())
            data, digest = read_snapshot(resolved, operation=f"Preview {operation}")
            with open_pdf_bytes(data) as pdf:
                refuse_if_signed(pdf, f"previewing {operation}")
                total_pages += len(pdf.pages)
                any_widgets = any_widgets or (detect_form_widgets(pdf) > 0)
                any_session = any_session or has_embedded_session(pdf)
                any_attachments = any_attachments or (len(pdf.attachments) > 0)
                any_labels = any_labels or ("/PageLabels" in pdf.Root)
                any_tags = any_tags or ("/StructTreeRoot" in pdf.Root)
                if "/Outlines" in pdf.Root:
                    any_bookmarks = True
                for pg in pdf.pages:
                    if pg.obj.get("/Annots"):
                        any_annotations = True
                        break
            input_hashes[resolved] = digest
        else:
            resolved, digest = _hash_file(raw_p, label="Nested input file")
            input_hashes[resolved] = digest

    # Destination check
    output_file = command.get("output")
    output_dir = command.get("output_dir")
    destination = ""
    if operation in ("production_bates_batch", "production_attachments_extract", "production_workflow_run"):
        if not isinstance(output_dir, str) or not output_dir.strip():
            raise ProductionRefusal("MISSING_OUTPUT", f"{operation} requires output_dir.")
        destination = str(Path(output_dir).expanduser().resolve())
    elif isinstance(output_file, str) and output_file.strip():
        dest_p = Path(output_file).expanduser().resolve()
        destination = str(dest_p)
        if destination in input_hashes:
            raise ProductionRefusal("OVERWRITE_REFUSED", "Output path cannot overwrite an input file.")
        if os.path.lexists(dest_p):
            raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {dest_p.name}")
    else:
        raise ProductionRefusal("MISSING_OUTPUT", f"{operation} requires output path.")

    will_change.append(f"Execute {operation} writing separate output to {Path(destination).name}")
    if total_pages:
        will_change.append(f"Input PDF total pages inspected: {total_pages}")

    # Honest potential-loss disclosures grounded in actual input structure
    if operation in ("production_impose_nup", "production_impose_booklet", "production_tile_poster", "production_deskew"):
        if any_annotations:
            potential_losses.append("annotations_and_stamps_may_not_be_preserved")
        if any_widgets:
            potential_losses.append("interactive_form_widgets_may_be_dropped_or_flattened")
        if any_bookmarks:
            potential_losses.append("bookmarks_may_not_be_preserved")
        if any_attachments:
            potential_losses.append("attachments_may_not_be_preserved")
        if any_labels:
            potential_losses.append("page_labels_may_not_be_preserved")
        if any_tags:
            potential_losses.append("structure_tags_may_not_be_preserved")
        if any_session:
            potential_losses.append("embedded_ledgerpdf_session_may_not_be_preserved")
    elif operation == "production_normalize":
        if any_annotations:
            potential_losses.append("annotations_and_stamps_may_not_be_preserved")
        if any_widgets:
            potential_losses.append("form_field_values_may_not_be_preserved")
        if any_attachments:
            potential_losses.append("attachments_may_not_be_preserved")
    elif operation in ("production_cleanup_apply", "production_cleanup_ocr"):
        if any_annotations or any_widgets or any_bookmarks or any_attachments:
            potential_losses.append("non_native_pages_are_rasterized_metadata_may_change")
    elif operation == "production_assemble":
        if any_widgets:
            potential_losses.append("acroform_definitions_may_not_merge")
        if any_attachments:
            potential_losses.append("source_attachments_may_not_be_carried_over")
        if any_labels:
            potential_losses.append("source_page_labels_may_not_be_preserved")

    return {
        "operation": operation,
        "inputHashes": input_hashes,
        "destination": destination,
        "willChange": will_change,
        "potentialLosses": potential_losses,
        "sourcePageCount": total_pages,
        "dryRun": True,
    }
