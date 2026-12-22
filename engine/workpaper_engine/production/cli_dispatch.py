"""CLI dispatch for LedgerPDF Professional PDF Production Platform commands (prefix `production_`)."""

from __future__ import annotations

from typing import Any

from .common import ProductionRefusal, production_io_context

_COMMON_SHA = {"expected_sha256", "expectedSha256"}
_COMMON_CTX = {"authorized_inputs", "approved_output_roots"}

PRODUCTION_WRITE_COMMANDS: frozenset[str] = frozenset({
    "production_optimize",
    "production_page_boxes_edit",
    "production_crop_batch",
    "production_normalize",
    "production_deskew",
    "production_impose_nup",
    "production_impose_booklet",
    "production_tile_poster",
    "production_marks_apply",
    "production_marks_remove",
    "production_bates_batch",
    "production_a11y_repair",
    "production_pdfa_convert",
    "production_assemble",
    "production_regenerate_toc",
    "production_attachments_add",
    "production_attachments_remove",
    "production_attachments_extract",
    "production_portfolio_create",
    "production_cleanup_apply",
    "production_cleanup_ocr",
    "production_workflow_run",
})

ALLOWED_COMMAND_KEYS: dict[str, frozenset[str]] = {
    "production_preview": frozenset({
        "cmd", "operation", "path", "output", "output_dir", "input_paths", "items", "files",
        "documents", "attachment_path", "name", "watermark", "embedded_files", "associated_files",
        "profile", "options", "boxes", "page_range", "pageRange", "exclude_pages", "excludePages",
        "mode", "auto_whitespace", "margins", "odd_margins", "even_margins", "padding_pt",
        "target_size", "scale_mode", "offset_x", "offset_y", "offset_x_pt", "offset_y_pt",
        "printer_margin_pt", "printer_safe_margin_pt", "auto_orient", "auto_orientation",
        "dpi", "min_angle_deg", "per_sheet", "cols", "rows", "sheet_size", "landscape",
        "margin_pt", "gutter_pt", "allow_drop_widgets", "binding_edge", "overlap_pt",
        "mark_id", "markId", "header_footer", "headerFooter", "bates", "section_title",
        "sectionTitle", "date_str", "replace_existing_mark_id", "prefix", "suffix", "start",
        "digits", "position", "title", "language", "figure_alts", "figureAlts",
        "link_descriptions", "link_alts", "linkAlts", "widget_tooltips", "widgetTooltips",
        "reading_order_blocks", "reading_order", "readingOrder", "mark_artifacts",
        "artifact_indices", "artifactIndices", "level", "author", "include_toc",
        "include_index", "toc_heading", "description", "cover_note", "collision_policy",
        "exclude_blank_pages", "confirm_destructive", "confirmDestructive", "run_ocr",
        "backend", "workflow_id", "workflow", "filename_prefix", "filename_suffix",
        "dry_run", "checkpoint_path", "resume", "start_over", "max_files", "cancel_flag_path",
        "expected_sha256", "expectedSha256", "expected_sha256s", "attachment_expected_sha256",
    }),
    "production_space_analyze": frozenset({"cmd", "path"}),
    "production_optimize": frozenset({"cmd", "path", "output", "profile", "options", *_COMMON_SHA}),
    "production_page_boxes_inspect": frozenset({"cmd", "path", "page_range"}),
    "production_page_boxes_edit": frozenset({"cmd", "path", "output", "boxes", "page_range", *_COMMON_SHA}),
    "production_crop_batch": frozenset({
        "cmd", "path", "output", "mode", "auto_whitespace", "margins", "odd_margins",
        "even_margins", "padding_pt", "page_range", *_COMMON_SHA,
    }),
    "production_normalize": frozenset({
        "cmd", "path", "output", "target_size", "scale_mode", "offset_x", "offset_y",
        "offset_x_pt", "offset_y_pt", "printer_margin_pt", "printer_safe_margin_pt",
        "auto_orient", "auto_orientation", "page_range", *_COMMON_SHA,
    }),
    "production_deskew": frozenset({"cmd", "path", "output", "dpi", "min_angle_deg", *_COMMON_SHA}),
    "production_impose_nup": frozenset({
        "cmd", "path", "output", "per_sheet", "cols", "rows", "sheet_size",
        "landscape", "margin_pt", "gutter_pt", "allow_drop_widgets", *_COMMON_SHA,
    }),
    "production_impose_booklet": frozenset({
        "cmd", "path", "output", "binding_edge", "sheet_size", "margin_pt", *_COMMON_SHA,
    }),
    "production_tile_poster": frozenset({
        "cmd", "path", "output", "cols", "rows", "overlap_pt", "page_range", *_COMMON_SHA,
    }),
    "production_marks_preview": frozenset({
        "cmd", "path", "header_footer", "headerFooter", "watermark", "bates",
        "page_range", "pageRange", "exclude_pages", "excludePages",
        "section_title", "sectionTitle", "date_str", "preview_page_index",
    }),
    "production_marks_apply": frozenset({
        "cmd", "path", "output", "mark_id", "markId", "header_footer", "headerFooter",
        "watermark", "bates", "page_range", "pageRange", "exclude_pages", "excludePages",
        "section_title", "sectionTitle", "date_str", "replace_existing_mark_id", *_COMMON_SHA,
    }),
    "production_marks_remove": frozenset({"cmd", "path", "output", "mark_id", "markId", *_COMMON_SHA}),
    "production_bates_batch": frozenset({
        "cmd", "documents", "output_dir", "prefix", "suffix", "start", "digits", "position",
    }),
    "production_a11y_audit": frozenset({"cmd", "path", "run_external_validator"}),
    "production_a11y_tree": frozenset({"cmd", "path"}),
    "production_a11y_repair": frozenset({
        "cmd", "path", "output", "title", "language", "figure_alts", "figureAlts",
        "link_descriptions", "link_alts", "linkAlts", "widget_tooltips", "widgetTooltips",
        "reading_order_blocks", "reading_order", "readingOrder",
        "mark_artifacts", "artifact_indices", "artifactIndices", *_COMMON_SHA,
    }),
    "production_standards_inspect": frozenset({"cmd", "path"}),
    "production_preflight_profile": frozenset({"cmd", "path", "profile"}),
    "production_pdfa_convert": frozenset({
        "cmd", "path", "output", "profile", "level", "title", "author",
        "embedded_files", "associated_files", *_COMMON_SHA,
    }),
    "production_assemble": frozenset({
        "cmd", "items", "output", "title", "include_toc", "include_index", "toc_heading",
    }),
    "production_regenerate_toc": frozenset({"cmd", "path", "output", "toc_heading", *_COMMON_SHA}),
    "production_attachments_inspect": frozenset({"cmd", "path"}),
    "production_attachments_add": frozenset({
        "cmd", "path", "output", "attachment_path", "name", "display_name",
        "description", "attachment_expected_sha256", *_COMMON_SHA,
    }),
    "production_attachments_remove": frozenset({"cmd", "path", "output", "name", *_COMMON_SHA}),
    "production_attachments_extract": frozenset({
        "cmd", "path", "output_dir", "collision_policy", *_COMMON_SHA,
    }),
    "production_portfolio_create": frozenset({
        "cmd", "items", "files", "output", "title", "cover_note", "description",
    }),
    "production_cleanup_classify": frozenset({"cmd", "path"}),
    "production_cleanup_blanks": frozenset({
        "cmd", "path", "ink_fraction_threshold", "white_level", "dpi",
    }),
    "production_cleanup_preview": frozenset({"cmd", "path", "page_index", "dpi", "options"}),
    "production_cleanup_apply": frozenset({
        "cmd", "path", "output", "options", "dpi", "exclude_blank_pages",
        "confirm_destructive", "confirmDestructive", *_COMMON_SHA,
    }),
    "production_cleanup_ocr": frozenset({
        "cmd", "path", "output", "options", "dpi", "exclude_blank_pages",
        "confirm_destructive", "confirmDestructive", "run_ocr", "backend", *_COMMON_SHA,
    }),
    "production_workflows_list": frozenset({"cmd"}),
    "production_workflow_run": frozenset({
        "cmd", "workflow_id", "workflow", "input_paths", "output_dir",
        "filename_prefix", "filename_suffix", "collision_policy", "dry_run",
        "section_title", "checkpoint_path", "resume", "start_over", "max_files", "cancel_flag_path",
        "expected_sha256s",
    }),
}


def handle_production_command(command: dict[str, Any]) -> dict[str, Any] | None:
    cmd = str(command.get("cmd") or "")
    if not cmd.startswith("production_"):
        return None
    try:
        allowed = ALLOWED_COMMAND_KEYS.get(cmd)
        if allowed is None:
            return {"ok": False, "code": "UNKNOWN_COMMAND", "error": f"Unknown production command: {cmd}"}
        unknown = sorted(set(command.keys()) - (allowed | _COMMON_CTX))
        if unknown:
            raise ProductionRefusal(
                "UNKNOWN_PARAMETER",
                f"Unknown parameter(s) for {cmd}: {', '.join(unknown)}",
            )
        auth_inputs = command.get("authorized_inputs")
        approved_roots = command.get("approved_output_roots")
        if cmd in PRODUCTION_WRITE_COMMANDS:
            if not isinstance(auth_inputs, dict) or not auth_inputs:
                raise ProductionRefusal(
                    "MISSING_HASH",
                    f"{cmd} requires non-empty authorized_inputs mapping real paths to SHA-256 hashes.",
                )
        elif auth_inputs is not None and (not isinstance(auth_inputs, dict) or not auth_inputs):
            raise ProductionRefusal(
                "MISSING_HASH",
                "authorized_inputs must be a non-empty mapping of real paths to SHA-256 hashes.",
            )
        if approved_roots is not None and not isinstance(approved_roots, list):
            raise ProductionRefusal("INVALID_PARAMETER", "approved_output_roots must be a list of paths.")
        with production_io_context(auth_inputs, approved_roots):
            result = _dispatch(cmd, command)
        if result is None:
            return {"ok": False, "code": "UNKNOWN_COMMAND", "error": f"Unknown production command: {cmd}"}
        return {"ok": True, "result": result}
    except ProductionRefusal as exc:
        return {"ok": False, "code": exc.code, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — clean protocol error
        return {"ok": False, "code": "PRODUCTION_ERROR", "error": f"{type(exc).__name__}: {exc}"}


def _dispatch(cmd: str, c: dict[str, Any]) -> Any:
    if cmd == "production_preview":
        from .preview import preview_production_operation
        op = str(c.get("operation") or "")
        if op not in ALLOWED_COMMAND_KEYS or op in ("production_preview", "production_workflows_list"):
            raise ProductionRefusal("UNKNOWN_COMMAND", f"Unsupported preview operation: {op}")
        sub = {k: v for k, v in c.items() if k not in ("cmd", "operation")}
        return preview_production_operation(op, sub)

    # Phase 1: Optimization
    if cmd == "production_space_analyze":
        from .optimizer import analyze_space_usage
        return analyze_space_usage(c["path"])
    if cmd == "production_optimize":
        from .optimizer import optimize_pdf
        return optimize_pdf(
            c["path"],
            c["output"],
            profile=str(c.get("profile") or "office"),
            options=c.get("options"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )

    # Phase 2: Page Production
    if cmd == "production_page_boxes_inspect":
        from .page_production import inspect_page_boxes
        return inspect_page_boxes(c["path"], page_range=c.get("page_range"))
    if cmd == "production_page_boxes_edit":
        from .page_production import edit_page_boxes
        return edit_page_boxes(
            c["path"],
            c["output"],
            boxes=dict(c.get("boxes") or {}),
            page_range=c.get("page_range"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_crop_batch":
        from .page_production import crop_pages_batch
        mode = str(c.get("mode") or "auto_whitespace")
        return crop_pages_batch(
            c["path"],
            c["output"],
            auto_whitespace=bool(c.get("auto_whitespace", mode == "auto_whitespace")),
            margins=c.get("margins"),
            odd_margins=c.get("odd_margins"),
            even_margins=c.get("even_margins"),
            padding_pt=float(c.get("padding_pt", 12.0)),
            page_range=c.get("page_range"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_normalize":
        from .page_production import normalize_page_sizes
        return normalize_page_sizes(
            c["path"],
            c["output"],
            target_size=c.get("target_size") or "letter",
            scale_mode=str(c.get("scale_mode") or "fit"),
            offset_x_pt=float(c.get("offset_x_pt", c.get("offset_x", 0.0))),
            offset_y_pt=float(c.get("offset_y_pt", c.get("offset_y", 0.0))),
            printer_safe_margin_pt=float(c.get("printer_safe_margin_pt", c.get("printer_margin_pt", 0.0))),
            auto_orientation=bool(c.get("auto_orientation", c.get("auto_orient", False))),
            page_range=c.get("page_range"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_deskew":
        from .page_production import deskew_scanned_pages
        return deskew_scanned_pages(
            c["path"],
            c["output"],
            dpi=int(c.get("dpi", 150)),
            min_angle_deg=float(c.get("min_angle_deg", 0.5)),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_impose_nup":
        from .page_production import impose_nup
        per = int(c.get("per_sheet", 2))
        nup_map = {2: (2, 1), 4: (2, 2), 6: (3, 2), 8: (4, 2), 9: (3, 3), 12: (4, 3), 16: (4, 4)}
        default_cols, default_rows = nup_map.get(per, (2, 1))
        return impose_nup(
            c["path"],
            c["output"],
            cols=int(c.get("cols") or default_cols),
            rows=int(c.get("rows") or default_rows),
            sheet_size=c.get("sheet_size") or "letter",
            landscape=bool(c.get("landscape", True)),
            margin_pt=float(c.get("margin_pt", 18.0)),
            gutter_pt=float(c.get("gutter_pt", 12.0)),
            allow_drop_widgets=bool(c.get("allow_drop_widgets", False)),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_impose_booklet":
        from .page_production import impose_booklet
        return impose_booklet(
            c["path"],
            c["output"],
            binding_edge=str(c.get("binding_edge") or "left"),
            sheet_size=c.get("sheet_size") or "letter",
            margin_pt=float(c.get("margin_pt", 18.0)),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_tile_poster":
        from .page_production import tile_poster
        return tile_poster(
            c["path"],
            c["output"],
            cols=int(c.get("cols", 2)),
            rows=int(c.get("rows", 2)),
            overlap_pt=float(c.get("overlap_pt", 18.0)),
            page_range=c.get("page_range"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )

    # Phase 3: Headers, Footers, Watermarks & Bates
    if cmd == "production_marks_preview":
        from .marks_bates import preview_production_marks
        return preview_production_marks(
            c["path"],
            header_footer=c.get("header_footer") or c.get("headerFooter"),
            watermark=c.get("watermark"),
            bates=c.get("bates"),
            page_range=c.get("page_range") or c.get("pageRange"),
            exclude_pages=c.get("exclude_pages") or c.get("excludePages"),
            section_title=str(c.get("section_title") or c.get("sectionTitle") or ""),
            date_str=c.get("date_str"),
            preview_page_index=int(c.get("preview_page_index", 0)),
        )
    if cmd == "production_marks_apply":
        from .marks_bates import apply_production_marks
        return apply_production_marks(
            c["path"],
            c["output"],
            mark_id=c.get("mark_id") or c.get("markId"),
            header_footer=c.get("header_footer") or c.get("headerFooter"),
            watermark=c.get("watermark"),
            bates=c.get("bates"),
            page_range=c.get("page_range") or c.get("pageRange"),
            exclude_pages=c.get("exclude_pages") or c.get("excludePages"),
            section_title=str(c.get("section_title") or c.get("sectionTitle") or ""),
            date_str=c.get("date_str"),
            replace_existing_mark_id=c.get("replace_existing_mark_id"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_marks_remove":
        from .marks_bates import remove_production_marks
        return remove_production_marks(
            c["path"],
            c["output"],
            mark_id=c.get("mark_id") or c.get("markId"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_bates_batch":
        from .marks_bates import apply_bates_batch
        return apply_bates_batch(
            list(c.get("documents") or []),
            c["output_dir"],
            prefix=str(c.get("prefix") or "LP-"),
            suffix=str(c.get("suffix") or ""),
            start=int(c.get("start", 1)),
            digits=int(c.get("digits", 6)),
            position=str(c.get("position") or "bottom_right"),
        )

    # Phase 4: Accessibility
    if cmd == "production_a11y_audit":
        from .accessibility import audit_accessibility
        return audit_accessibility(c["path"], run_external_validator=bool(c.get("run_external_validator", False)))
    if cmd == "production_a11y_tree":
        from .accessibility import inspect_structure_tree
        return inspect_structure_tree(c["path"])
    if cmd == "production_a11y_repair":
        from .accessibility import repair_accessibility
        return repair_accessibility(
            c["path"],
            c["output"],
            title=c.get("title"),
            language=str(c.get("language") or "en-US"),
            figure_alts=c.get("figure_alts") or c.get("figureAlts"),
            link_descriptions=c.get("link_descriptions") or c.get("link_alts") or c.get("linkAlts"),
            widget_tooltips=c.get("widget_tooltips") or c.get("widgetTooltips"),
            reading_order_blocks=c.get("reading_order_blocks") or c.get("reading_order") or c.get("readingOrder"),
            mark_artifacts=c.get("mark_artifacts") or c.get("artifact_indices") or c.get("artifactIndices"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )

    # Phase 5: Standards & PDF/A
    if cmd == "production_standards_inspect":
        from .standards import inspect_standards
        return inspect_standards(c["path"])
    if cmd == "production_preflight_profile":
        from .standards import run_preflight_profile
        return run_preflight_profile(c["path"], profile=str(c.get("profile") or "pdfa-2b"))
    if cmd == "production_pdfa_convert":
        from .standards import convert_pdfa
        lvl = str(c.get("profile") or c.get("level") or "pdfa-2b")
        prof = lvl if lvl.startswith("pdfa-") else f"pdfa-{lvl}"
        return convert_pdfa(
            c["path"],
            c["output"],
            profile=prof,
            title=c.get("title"),
            author=str(c.get("author") or "LedgerPDF"),
            embedded_files=c.get("embedded_files") or c.get("associated_files"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )

    # Phase 6: Assembly & Portfolios
    if cmd == "production_assemble":
        from .assembly import assemble_documents
        return assemble_documents(
            list(c.get("items") or []),
            c["output"],
            title=str(c.get("title") or "Assembled Document"),
            include_toc=bool(c.get("include_toc", True)),
            include_index=bool(c.get("include_index", False)),
            toc_heading=str(c.get("toc_heading") or "Table of Contents"),
        )
    if cmd == "production_regenerate_toc":
        from .assembly import regenerate_toc
        return regenerate_toc(
            c["path"],
            c["output"],
            toc_heading=str(c.get("toc_heading") or "Table of Contents"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_attachments_inspect":
        from .assembly import inspect_attachments
        return inspect_attachments(c["path"])
    if cmd == "production_attachments_add":
        from .assembly import add_attachment
        return add_attachment(
            c["path"],
            c["output"],
            attachment_path=c["attachment_path"],
            name=c.get("name") or c.get("display_name"),
            description=str(c.get("description") or ""),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
            attachment_expected_sha256=c.get("attachment_expected_sha256"),
        )
    if cmd == "production_attachments_remove":
        from .assembly import remove_attachment
        return remove_attachment(
            c["path"],
            c["output"],
            name=c["name"],
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_attachments_extract":
        from .assembly import extract_attachments
        return extract_attachments(
            c["path"],
            c["output_dir"],
            collision_policy=str(c.get("collision_policy") or "refuse"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_portfolio_create":
        from .assembly import create_portfolio
        return create_portfolio(
            list(c.get("items") or c.get("files") or []),
            c["output"],
            title=str(c.get("title") or "PDF Portfolio"),
            cover_note=str(c.get("cover_note") or c.get("description") or ""),
        )

    # Phase 7: Cleanup & Restoration
    if cmd == "production_cleanup_classify":
        from .cleanup import classify_pages_native_vs_scanned
        return classify_pages_native_vs_scanned(c["path"])
    if cmd == "production_cleanup_blanks":
        from .cleanup import detect_blank_pages
        return detect_blank_pages(
            c["path"],
            ink_fraction_threshold=float(c.get("ink_fraction_threshold", 0.002)),
            white_level=int(c.get("white_level", 242)),
            dpi=float(c.get("dpi", 72.0)),
        )
    if cmd == "production_cleanup_preview":
        from .cleanup import preview_scan_cleanup
        return preview_scan_cleanup(
            c["path"],
            page_index=int(c.get("page_index", 0)),
            dpi=int(c.get("dpi", 120)),
            options=c.get("options"),
        )
    if cmd == "production_cleanup_apply":
        from .cleanup import apply_scan_cleanup
        return apply_scan_cleanup(
            c["path"],
            c["output"],
            options=c.get("options"),
            dpi=int(c.get("dpi", 150)),
            exclude_blank_pages=c.get("exclude_blank_pages"),
            confirm_destructive=bool(c.get("confirm_destructive") or c.get("confirmDestructive", False)),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )
    if cmd == "production_cleanup_ocr":
        from .cleanup import cleanup_and_ocr_with_provenance
        return cleanup_and_ocr_with_provenance(
            c["path"],
            c["output"],
            options=c.get("options"),
            dpi=int(c.get("dpi", 150)),
            exclude_blank_pages=c.get("exclude_blank_pages"),
            confirm_destructive=bool(c.get("confirm_destructive") or c.get("confirmDestructive", False)),
            run_ocr=bool(c.get("run_ocr", True)),
            backend=str(c.get("backend") or "auto"),
            expected_sha256=c.get("expected_sha256") or c.get("expectedSha256"),
        )

    # Phase 8: Batch Workflows
    if cmd == "production_workflows_list":
        from .workflows import list_workflows
        return {"workflows": list_workflows()}
    if cmd == "production_workflow_run":
        from .workflows import run_workflow
        return run_workflow(
            c.get("workflow_id") or c.get("workflow"),
            list(c.get("input_paths") or []),
            c["output_dir"],
            filename_prefix=str(c.get("filename_prefix") or ""),
            filename_suffix=str(c.get("filename_suffix") or "_prod"),
            collision_policy=str(c.get("collision_policy") or "suffix"),
            dry_run=bool(c.get("dry_run", False)),
            section_title=str(c.get("section_title") or "Engagement"),
            checkpoint_path=c.get("checkpoint_path"),
            resume=bool(c.get("resume", False)),
            start_over=bool(c.get("start_over", False)),
            max_files=c.get("max_files"),
            cancel_flag_path=c.get("cancel_flag_path"),
            expected_sha256s=c.get("expected_sha256s"),
        )

    return None
