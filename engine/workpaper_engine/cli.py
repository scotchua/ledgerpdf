"""Sidecar CLI: one JSON command on stdin -> one JSON result on stdout.

This is the process boundary the Electron shell will spawn. Keeping it to
plain JSON over stdio keeps PDF behavior identical across platforms and makes
the engine independently testable (criterion 9 of the Phase 0 spike).

Usage:
    echo '{"cmd": "probe", "path": "/abs/file.pdf"}' | python -m workpaper_engine.cli
    echo '{"cmd": "export", "binder": {...}}'         | python -m workpaper_engine.cli

Errors are reported as {"ok": false, "error": "..."} with exit code 1 —
never a traceback on stdout (stdout is the protocol channel).

**The protocol is UTF-8 in both directions, explicitly, on every platform.**
Not the locale encoding — see `_read_command`. A preparer's em dash, curly
quote or accented client name has to survive this boundary unchanged, and on
Windows the default did not carry them.
"""

from __future__ import annotations

import io
import json
import signal
import sys
import traceback

try:
    import pikepdf
except ImportError:  # pragma: no cover — allows Document Intelligence CLI dispatch in minimal environments
    pikepdf = None  # type: ignore[assignment]

from . import __version__


def _open_binder(path: str) -> dict:
    """Read a saved binder: recover the session and report page integrity.

    A PDF with no embedded session is not an error — it is an ordinary file
    someone is importing, which is the normal case. The caller decides.
    """
    from . import session_store
    data, digest = session_store.read_version(path)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        return {**session_store.read_session(pdf), "file_sha256": digest}


def _handle_docintel_render_page(command: dict) -> dict:
    """Render a PDF page inside an approved root as a base64 PNG data URL for desktop preview."""
    import base64
    import io
    import pypdfium2 as pdfium
    from .document_intelligence import PDFIUM_LOCK
    from .document_intelligence.mcp_tools import SecureMcpAdapter

    roots = command.get("approved_roots") or []
    files = command.get("approved_files") or []
    outputs = command.get("approved_outputs") or []
    adapter = SecureMcpAdapter(roots, approved_files=files, approved_outputs=outputs, state_dir=command.get("state_dir"))
    safe_path = adapter._assert_approved_path(str(command.get("path") or ""), must_exist=True, for_write=False)
    page_index = int(command.get("page_index", 0))
    scale = float(command.get("scale", 1.5))
    source: str | bytes = str(safe_path)
    receipt = {}
    if "expected_sha256" in command:
        # Bind the page pixels to the very bytes used for recognition. A hash
        # followed by reopening the path could render a different PDF.
        from .pdf_snapshot import read_pdf_snapshot
        expected = command["expected_sha256"]
        if not isinstance(expected, str) or not expected:
            return {"ok": False, "error": {"code": "INVALID_REQUEST", "message": "Missing OCR source digest."}}
        try:
            source, digest = read_pdf_snapshot(str(safe_path), operation="OCR preview", expected=expected)
        except (ValueError, OSError):
            return {"ok": False, "error": {"code": "STALE_DOCUMENT_SHA256", "message": "Run OCR again to refresh the preview."}}
        receipt["fileSha256"] = digest
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(source)
        try:
            if page_index < 0 or page_index >= len(doc):
                return {"ok": False, "error": {"code": "PAGE_OUT_OF_RANGE", "message": f"Page {page_index} out of range (0..{len(doc)-1})."}}
            page = doc[page_index]
            pil_img = page.render(scale=max(0.5, min(scale, 3.0))).to_pil()
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            return {
                "ok": True,
                "result": {
                    "pageIndex": page_index,
                    "pageCount": len(doc),
                    **receipt,
                    "width": pil_img.width,
                    "height": pil_img.height,
                    "pngDataUrl": f"data:image/png;base64,{encoded}",
                },
            }
        finally:
            doc.close()


def handle(command: dict) -> dict:
    cmd = command.get("cmd")
    if cmd == "ping":
        return {"ok": True, "engine": "workpaper_engine", "version": __version__}
    if cmd == "docintel_list_tools":
        from .document_intelligence.mcp_tools import MCP_TOOL_NAMES, WRITE_TOOLS
        return {
            "ok": True,
            "result": {
                "tools": [
                    {
                        "name": name,
                        "mutating": name in WRITE_TOOLS,
                        "requiresApprovedRoot": True,
                        "previewBeforeWrite": name in WRITE_TOOLS,
                    }
                    for name in MCP_TOOL_NAMES
                ]
            },
        }
    if cmd == "docintel_invoke":
        from .document_intelligence.mcp_tools import SecureMcpAdapter
        roots = command.get("approved_roots") or []
        files = command.get("approved_files") or []
        outputs = command.get("approved_outputs") or []
        adapter = SecureMcpAdapter(
            roots,
            approved_files=files,
            approved_outputs=outputs,
            approved_output_folders=command.get("approved_output_folders") or [],
            state_dir=command.get("state_dir"),
        )
        envelope = adapter.invoke(str(command.get("tool") or ""), dict(command.get("args") or {}))
        return {"ok": bool(envelope.get("ok")), "result": envelope}
    if cmd == "docintel_render_page":
        rendered = _handle_docintel_render_page(command)
        return {"ok": bool(rendered.get("ok")), "result": rendered}
    if cmd == "canonicalize_stamp":
        from .graphic_stamps import canonicalize_stamp
        return {"ok": True, "asset": canonicalize_stamp(command)}
    if cmd == "verify_stamp_asset":
        from .graphic_stamps import normalized_asset
        return {"ok": True, "asset": normalized_asset(command.get("asset"))}
    if cmd == "probe":
        from .probe import probe_pdf
        return {"ok": True, "probe": probe_pdf(command["path"])}
    if cmd == "text":
        from .text import extract_text
        return {"ok": True, "text": extract_text(command)}
    if cmd == "source_comments":
        from .source_comments import source_comments
        return {"ok": True, "result": source_comments(command)}
    if cmd == "extract_info":
        from .extract_pages import extract_info
        return {"ok": True, "result": extract_info(command)}
    if cmd == "searchable_copy_info":
        from .searchable_copy import searchable_copy_info
        return {"ok": True, "result": searchable_copy_info(command)}
    if cmd == "document_properties_info":
        from .document_properties_copy import document_properties_info
        return {"ok": True, "result": document_properties_info(command)}
    if cmd == "document_properties_preview":
        from .document_properties_copy import document_properties_preview
        return {"ok": True, "result": document_properties_preview(command)}
    if cmd == "document_properties_apply":
        from .document_properties_copy import document_properties_apply
        return {"ok": True, "result": document_properties_apply(command)}
    if cmd in ("redaction_copy_info", "redaction_copy_preview", "redaction_copy_apply"):
        from .redaction_copy import redaction_copy
        return {"ok": True, "result": redaction_copy(command, cmd.removeprefix("redaction_copy_"))}
    if cmd in ("redaction_batch_preview", "redaction_batch_apply"):
        from .redaction_copy import redaction_batch
        return {"ok": True, "result": redaction_batch(command, cmd.removeprefix("redaction_batch_"))}
    if cmd == "searchable_copy_preview":
        from .searchable_copy import searchable_copy_preview
        return {"ok": True, "result": searchable_copy_preview(command)}
    if cmd == "searchable_copy_apply":
        from .searchable_copy import searchable_copy_apply
        return {"ok": True, "result": searchable_copy_apply(command)}
    if cmd == "replace_check":
        from .replace_check import replace_check
        return {"ok": True, "result": replace_check(command)}
    if cmd == "searchable_copy_batch":
        from .searchable_copy import searchable_copy_batch
        return {"ok": True, "result": searchable_copy_batch(command)}
    if cmd in ("crop_page_info", "crop_page_preview", "crop_page_apply"):
        from .crop_page import crop_page
        return {"ok": True, "result": crop_page(command, cmd.removeprefix("crop_page_"))}
    if cmd in ("native_note_info", "native_note_preview", "native_note_apply"):
        from .native_note_copy import native_note
        return {"ok": True, "result": native_note(command, cmd.removeprefix("native_note_"))}
    if cmd in ("text_highlight_info", "text_highlight_find", "text_highlight_preview", "text_highlight_apply"):
        from .text_highlight_copy import text_highlight
        return {"ok": True, "result": text_highlight(command, cmd.removeprefix("text_highlight_"))}
    if cmd in ("comment_reply_info", "comment_reply_preview", "comment_reply_apply"):
        from .comment_reply_copy import comment_reply
        return {"ok": True, "result": comment_reply(command, cmd.removeprefix("comment_reply_"))}
    if cmd in ("extract_preview", "extract_apply"):
        from .extract_pages import extract_selection
        return {"ok": True, "result": extract_selection(command, apply=cmd == "extract_apply")}
    if cmd == "sanitize_copy":
        from .sanitize_copy import sanitize_copy
        return {"ok": True, "result": sanitize_copy(command)}
    if cmd == "stamp_copy":
        from .stamp_copy import stamp_copy
        return {"ok": True, "result": stamp_copy(command)}
    if cmd == "edit_copy_targets":
        from .edit_copy import edit_copy_targets
        return {"ok": True, "result": edit_copy_targets(command)}
    if cmd == "edit_copy_preview":
        from .edit_copy import edit_copy_preview
        return {"ok": True, "result": edit_copy_preview(command)}
    if cmd == "edit_copy_apply":
        from .edit_copy import edit_copy_apply
        return {"ok": True, "result": edit_copy_apply(command)}
    if cmd == "edit_copy_restore":
        from .edit_copy_restore import restore_edit_copy
        return {"ok": True, "result": restore_edit_copy(command)}
    if cmd == "exception_register_preview":
        from .exception_register import exception_register_preview
        return {"ok": True, "result": exception_register_preview(command)}
    if cmd == "exception_register_workbook":
        from .exception_register import exception_register_workbook
        return {"ok": True, "result": exception_register_workbook(command)}
    if cmd == "form_fields":
        from .form_copy import form_fields
        return {"ok": True, "result": form_fields(command)}
    if cmd == "form_fill_preview":
        from .form_copy import form_fill_preview
        return {"ok": True, "result": form_fill_preview(command)}
    if cmd == "form_fill_apply":
        from .form_copy import form_fill_apply
        return {"ok": True, "result": form_fill_apply(command)}
    if cmd == "form_batch_preview":
        from .form_copy import form_batch_preview
        return {"ok": True, "result": form_batch_preview(command)}
    if cmd == "form_batch_apply":
        from .form_copy import form_batch_apply
        return {"ok": True, "result": form_batch_apply(command)}
    if cmd == "form_calc_preview":
        from .form_copy import form_calc_preview
        return {"ok": True, "result": form_calc_preview(command)}
    if cmd == "form_author_preview":
        from .form_author import form_author_preview
        return {"ok": True, "result": form_author_preview(command)}
    if cmd == "form_author_apply":
        from .form_author import form_author_apply
        return {"ok": True, "result": form_author_apply(command)}
    if cmd == "form_author_draft_fill":
        from .form_author import form_author_draft_fill
        return {"ok": True, "result": form_author_draft_fill(command)}
    if cmd == "compare_pdf_info":
        from .compare_pages import compare_pdf_info
        return {"ok": True, "result": compare_pdf_info(command)}
    if cmd == "compare_pdf_pages":
        from .compare_pages import compare_pdf_pages
        return {"ok": True, "result": compare_pdf_pages(command)}
    if cmd == "compare_pdf_range":
        from .compare_pages import compare_pdf_range
        return {"ok": True, "result": compare_pdf_range(command)}
    if cmd == "revision_index_align":
        from .revision.descriptors import index_document
        from .revision.alignment import align_documents
        bi = index_document(
            command["beforePath"],
            expected_sha256=command.get("beforeSha256"),
            fast_mode=bool(command.get("fastMode", False)),
            render_visual=bool(command.get("renderVisual", True)),
        )
        ai = index_document(
            command["afterPath"],
            expected_sha256=command.get("afterSha256"),
            fast_mode=bool(command.get("fastMode", False)),
            render_visual=bool(command.get("renderVisual", True)),
        )
        al = align_documents(bi, ai, overrides=command.get("overrides"))
        return {"ok": True, "result": {
            "beforeName": bi["fileName"],
            "afterName": ai["fileName"],
            "beforeSettingsHash": bi["settingsHash"],
            "afterSettingsHash": ai["settingsHash"],
            "alignment": al,
        }}
    if cmd == "revision_diff_pair":
        from .revision.diff_engine import compare_aligned_pair
        from .revision.financial import compare_financial_schedules
        diff = compare_aligned_pair(
            command["beforePath"],
            command["afterPath"],
            int(command["beforePage"]),
            int(command["afterPage"]),
            suppress_scan_noise=bool(command.get("suppressScanNoise", True)),
            suppress_background=bool(command.get("suppressBackground", True)),
        )
        fin = compare_financial_schedules(
            diff["beforeLines"],
            diff["afterLines"],
            prior_waivers=command.get("priorWaivers"),
            page_context={"beforePage": int(command["beforePage"]), "afterPage": int(command["afterPage"])},
            text_truncated=bool(diff["textTruncated"]),
        )
        return {"ok": True, "result": {"diff": diff, "financial": fin}}
    if cmd == "revision_rollforward_preview":
        from .revision.rollforward import preview_rollforward
        res = preview_rollforward(
            command["alignment"],
            prior_binder_path=command.get("priorBinderPath"),
            prior_session=command.get("priorSession"),
            before_pdf_path=command.get("beforePath"),
            after_pdf_path=command.get("afterPath"),
            changed_before_pages=set(command.get("changedBeforePages")) if command.get("changedBeforePages") is not None else None,
        )
        return {"ok": True, "result": res}
    if cmd == "revision_rollforward_apply":
        from .revision.rollforward import apply_rollforward
        res = apply_rollforward(
            command["preview"],
            revised_after_path=command["revisedAfterPath"],
            output_binder_path=command["outputBinderPath"],
            selected_item_ids=list(command["selectedItemIds"]),
            expected_preview_id=command["expectedPreviewId"],
            expected_after_sha256=command["expectedAfterSha256"],
            actor_kind=str(command.get("actorKind", "human")),
            agent_run=command.get("agentRun"),
            prior_binder_path=command.get("priorBinderPath"),
        )
        return {"ok": True, "result": res}
    if cmd == "revision_report_preview":
        from .revision.reports import preview_report_summary
        res = preview_report_summary(
            command["alignment"],
            financial_findings=command.get("financialFindings"),
            flagged_year_checks=command.get("flaggedYearChecks"),
            rollforward_preview=command.get("rollforwardPreview"),
            decisions=command.get("decisions"),
            incomplete_pairs=command.get("incompletePairs"),
            compared_pairs=command.get("comparedPairs"),
        )
        return {"ok": True, "result": res}
    if cmd == "revision_report_export":
        from .revision.reports import export_revision_reports
        res = export_revision_reports(
            command["alignment"],
            output_dir=command["outputDir"],
            stem=str(command.get("stem", "revision-report")),
            financial_findings=command.get("financialFindings"),
            flagged_year_checks=command.get("flaggedYearChecks"),
            rollforward_preview=command.get("rollforwardPreview"),
            decisions=command.get("decisions"),
            incomplete_pairs=command.get("incompletePairs"),
            compared_pairs=command.get("comparedPairs"),
        )
        return {"ok": True, "result": res}
    if cmd == "revision_session_save":
        from .revision.session_store_compare import save_comparison_session
        return {"ok": True, "result": save_comparison_session(command["session"], command["outputPath"])}
    if cmd == "revision_session_load":
        from .revision.session_store_compare import load_comparison_session
        return {"ok": True, "result": load_comparison_session(
            command["sessionPath"],
            before_path=command.get("beforePath"),
            after_path=command.get("afterPath"),
        )}
    if cmd == "inspect_pdf_accessibility":
        from .accessibility_inspection import inspect_pdf_accessibility
        return {"ok": True, "result": inspect_pdf_accessibility(command)}
    if cmd == "print_preflight":
        from .print_preflight import print_preflight
        return {"ok": True, "result": print_preflight(command)}
    if cmd == "verify_vector_spool":
        from .print_preflight import verify_vector_spool
        return {"ok": True, "result": verify_vector_spool(command)}
    if cmd == "export_pdfa_copy":
        from .pdfa_export import export_pdfa_copy
        return {"ok": True, "result": export_pdfa_copy(command)}
    if cmd == "search_sensitive_text":
        from .text_redaction import search_sensitive_text
        return {"ok": True, "result": search_sensitive_text(command)}
    if cmd == "redact_sensitive_text_preview":
        from .text_redaction import redact_sensitive_text
        return {"ok": True, "result": redact_sensitive_text(command, mode="preview")}
    if cmd == "redact_sensitive_text_apply":
        from .text_redaction import redact_sensitive_text
        return {"ok": True, "result": redact_sensitive_text(command, mode="apply")}
    if cmd == "read_comment_statuses":
        from .comment_status_copy import read_comment_statuses
        return {"ok": True, "result": read_comment_statuses(command)}
    if cmd == "set_comment_status_copy":
        from .comment_status_copy import set_comment_status_copy
        return {"ok": True, "result": set_comment_status_copy(command)}
    if cmd == "export_xfdf":
        from .xfdf_exchange import export_xfdf
        return {"ok": True, "result": export_xfdf(command)}
    if cmd == "import_xfdf":
        from .xfdf_exchange import import_xfdf
        return {"ok": True, "result": import_xfdf(command)}
    if cmd == "validate_pdf_signatures":
        from .pdf_signatures import validate_pdf_signatures
        return {"ok": True, "result": validate_pdf_signatures(command)}
    if cmd == "sign_pdf_copy":
        from .pdf_signatures import sign_pdf_copy
        return {"ok": True, "result": sign_pdf_copy(command)}
    if cmd == "validate_accessible_file":
        from .accessible_export import validate_accessible_file
        return {"ok": True, "result": validate_accessible_file(command)}
    if cmd == "image_copy_targets":
        from .image_copy import image_copy_targets
        return {"ok": True, "result": image_copy_targets(command)}
    if cmd == "image_copy_preview":
        from .image_copy import image_copy_preview
        return {"ok": True, "result": image_copy_preview(command)}
    if cmd == "image_copy_apply":
        from .image_copy import image_copy_apply
        return {"ok": True, "result": image_copy_apply(command)}
    if cmd == "cells":
        # A spreadsheet as DATA. The rendered page loses which column a figure
        # sits in, which on a trial balance is the whole meaning.
        from .sheets import read_cells
        from .sources import as_imported
        with as_imported(command["path"], command.get("imported_sha256")) as path:
            return {"ok": True, "cells": read_cells(path)}
    if cmd == "materialize":
        # The pages a non-PDF source BECOMES, as PDF bytes. The renderer shows a
        # spreadsheet by displaying exactly the pages that will be exported,
        # rather than a separate preview that could drift from the binder.
        from .sources import materialize_source
        return {"ok": True, "pdf_base64": materialize_source(command["path"])}
    if cmd == "bookmark_index_preview":
        from .bookmark_index import bookmark_index_preview
        return {"ok": True, "result": bookmark_index_preview(command)}
    if cmd == "recipient_page_preview":
        from .recipient_page_preview import recipient_page_preview
        return {"ok": True, "result": recipient_page_preview(command)}
    if cmd == "export":
        from .binder import export_binder
        return {"ok": True, "result": export_binder(command["binder"])}
    if cmd == "page_export":
        from .page_export import export_pages
        return {"ok": True, "result": export_pages(command)}
    if cmd == "open_binder":
        return {"ok": True, "binder": _open_binder(command["path"])}
    if cmd == "clean_copy":
        from . import session_store
        return {
            "ok": True,
            "result": session_store.clean_copy(
                command["path"], command["output"], command.get("expected_sha256")),
        }
    if cmd == "compress_copy":
        from .compress_copy import compress_copy
        return {"ok": True, "result": compress_copy(command)}
    if cmd == "table_export":
        from .table_export import table_export
        return {"ok": True, "result": table_export(command)}
    if cmd == "native_edit_inspect":
        from .native_editor.api import native_edit_inspect
        return {"ok": True, "result": native_edit_inspect(command)}
    if cmd == "native_edit_inspect_fonts":
        from .native_editor.api import native_edit_inspect_fonts
        return {"ok": True, "result": native_edit_inspect_fonts(command)}
    if cmd == "native_edit_inspect_accessibility":
        from .native_editor.api import native_edit_inspect_accessibility
        return {"ok": True, "result": native_edit_inspect_accessibility(command)}
    if cmd == "native_edit_preview":
        from .native_editor.api import native_edit_preview
        return {"ok": True, "result": native_edit_preview(command)}
    if cmd == "native_edit_apply":
        from .native_editor.api import native_edit_apply
        return {"ok": True, "result": native_edit_apply(command)}
    if cmd == "native_edit_compare":
        from .native_editor.api import native_edit_compare
        return {"ok": True, "result": native_edit_compare(command)}
    if cmd == "split_pdf_info":
        from .split_pdf import split_pdf_info
        return {"ok": True, "result": split_pdf_info(command)}
    if cmd == "split_pdf_preview":
        from .split_pdf import split_pdf
        return {"ok": True, "result": split_pdf(command, apply=False)}
    if cmd == "split_pdf_apply":
        from .split_pdf import split_pdf
        return {"ok": True, "result": split_pdf(command, apply=True)}
    if isinstance(cmd, str) and cmd.startswith("production_"):
        from .production.cli_dispatch import handle_production_command
        handled = handle_production_command(command)
        if handled is not None:
            return handled
    return {"ok": False, "error": f"unknown cmd: {cmd!r}"}


def _read_command() -> dict:
    """Read the JSON command as UTF-8, whatever the platform locale says.

    `sys.stdin.read()` decodes using the locale encoding. On macOS and Linux
    that is UTF-8 and everything worked; on Windows it is the ANSI codepage —
    cp1252 on an en-US machine — while the Electron shell on the other end of
    the pipe always writes UTF-8. So every non-ASCII character a preparer typed
    was silently corrupted crossing the process boundary: an em dash arrived as
    "â€"", and a client named Peña arrived as PeÃ±a.

    It surfaced as a tape title exporting mojibake, but the tape was incidental
    — the same corruption reached status labels, stamps, text boxes, bookmark
    titles and file paths, and it reached them before any of the escaping in
    appearance.py could see them. That escaping was already correct; it was
    faithfully encoding characters that had been wrong since they were read.

    Reading the byte stream and decoding it here makes the protocol UTF-8 on
    both platforms, which is what the shell has always sent.
    """
    raw = getattr(sys.stdin, "buffer", None)
    if raw is None:  # pragma: no cover — a frozen build without a byte stream
        return json.loads(sys.stdin.read())
    return json.loads(raw.read().decode("utf-8"))


def _write_result(result: dict) -> None:
    """Write the JSON reply as UTF-8, for the same reason.

    `json.dumps` escapes non-ASCII to \\uXXXX by default, so today this side of
    the protocol is pure ASCII and cannot be corrupted by the locale. Writing
    bytes anyway means that guarantee lives here, next to the read, instead of
    resting on a keyword argument nobody passes and a future change could flip.
    """
    payload = (json.dumps(result) + "\n").encode("utf-8")
    out = getattr(sys.stdout, "buffer", None)
    if out is None:  # pragma: no cover — as above
        sys.stdout.write(payload.decode("utf-8"))
        return
    out.write(payload)
    out.flush()


def main() -> int:
    # The host kills a stalled or oversized engine with SIGTERM. Python's
    # default handler terminates without running `finally` blocks, which left
    # a hidden export or working-copy temp file of client pages in the
    # engagement folder. Turning the signal into SystemExit lets the
    # context managers in binder.py and session_store.py clean up.
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    command: dict | None = None
    try:
        command = _read_command()
        result = handle(command)
    except Exception as exc:  # noqa: BLE001 — protocol boundary
        if isinstance(command, dict) and command.get("cmd") == "inspect_pdf_accessibility":
            # Paths and parser diagnostics can contain document text. This
            # inspection has a deliberately scalar-only public boundary.
            from .accessibility_inspection import AccessibilitySourceChanged
            result = {"ok": False, "error": (
                "ACCESSIBILITY_SOURCE_CHANGED" if isinstance(exc, AccessibilitySourceChanged)
                else "ACCESSIBILITY_OPERATION_REFUSED")}
        elif isinstance(command, dict) and command.get("cmd") == "source_comments":
            # Paths, parser diagnostics and annotation text never travel in an
            # error. Only the two fixed, path-free refusals can leave.
            from .source_comments import REFUSED, CommentsRefusal, CommentsSourceChanged
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, (CommentsRefusal, CommentsSourceChanged))
                      else REFUSED}
        elif isinstance(command, dict) and command.get("cmd") in {
            "native_note_info", "native_note_preview", "native_note_apply"
        }:
            # Client text and paths never leave in an error: only the fixed,
            # path-free NOTE_* refusal text does.
            from .native_note_copy import NoteRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, NoteRefusal)
                      else "NOTE_OPERATION_REFUSED: The PDF note copy could not be prepared."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "text_highlight_info", "text_highlight_find", "text_highlight_preview", "text_highlight_apply"
        }:
            # Document text and paths never leave in an error: only the fixed,
            # path-free HIGHLIGHT_* refusal text does.
            from .text_highlight_copy import HighlightRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, HighlightRefusal)
                      else "HIGHLIGHT_OPERATION_REFUSED: The PDF highlight copy could not be prepared."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "comment_reply_info", "comment_reply_preview", "comment_reply_apply"
        }:
            # Comment text and paths never leave in an error: only the fixed,
            # path-free REPLY_* refusal text does.
            from .comment_reply_copy import ReplyRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, ReplyRefusal)
                      else "REPLY_OPERATION_REFUSED: The PDF reply copy could not be prepared."}
        elif isinstance(command, dict) and command.get("cmd") == "recipient_page_preview":
            # Source paths and parser diagnostics can contain client text. The
            # preview operation reports only its fixed refusal messages, never
            # the exception type, a traceback or any other detail.
            result = {"ok": False,
                      "error": str(exc) if getattr(exc, "recipient_preview_public", False) is True
                      else "RECIPIENT_PREVIEW_EXPORT_FAILED: The recipient PDF could not be prepared."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "document_properties_info", "document_properties_preview", "document_properties_apply"
        }:
            from .document_properties_copy import DocumentPropertiesRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, DocumentPropertiesRefusal)
                      else "DOC_PROPERTIES_OPERATION_REFUSED: The PDF could not be inspected or copied."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "form_author_preview", "form_author_apply", "form_author_draft_fill"
        }:
            # Client PDF paths and parser diagnostics stay out of the reply.
            from .form_author import FormAuthorRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, FormAuthorRefusal)
                      else "FORM_UNSAFE_DOCUMENT: The PDF could not be inspected or authored."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "validate_pdf_signatures", "sign_pdf_copy"
        }:
            # Never leak certificate passwords, keys, or tracebacks in CLI error responses (SG-2).
            command.pop("certificate_password", None)
            from .pdf_signatures import PdfSignatureRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, PdfSignatureRefusal)
                      else "SIG_OPERATION_FAILED: The PDF signature operation could not be completed."}
        elif isinstance(command, dict) and command.get("cmd") == "form_calc_preview":
            from .form_copy import FormCopyRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, FormCopyRefusal)
                      else "FORM_UNSAFE_DOCUMENT: The PDF calculation could not be previewed."}
        elif isinstance(command, dict) and command.get("cmd") in {
            "native_edit_inspect", "native_edit_inspect_fonts", "native_edit_inspect_accessibility",
            "native_edit_preview", "native_edit_apply", "native_edit_compare"
        }:
            from .native_editor.models import NativeEditRefusal
            if isinstance(exc, NativeEditRefusal):
                result = {"ok": False, "error": f"{exc.code}: {exc.message}", "code": exc.code, "details": exc.details}
            elif isinstance(exc, FileExistsError):
                result = {"ok": False, "error": "OUTPUT_EXISTS: Output destination already exists.", "code": "OUTPUT_EXISTS"}
            elif isinstance(exc, PermissionError):
                result = {"ok": False, "error": "OUTPUT_PERMISSION_DENIED: Cannot write to output path.", "code": "OUTPUT_PERMISSION_DENIED"}
            elif isinstance(exc, OSError):
                result = {"ok": False, "error": f"OUTPUT_WRITE_FAILED: {type(exc).__name__}", "code": "OUTPUT_WRITE_FAILED"}
            else:
                result = {"ok": False, "error": f"NATIVE_EDIT_REFUSED: {type(exc).__name__}", "code": "NATIVE_EDIT_REFUSED"}
        elif isinstance(command, dict) and command.get("cmd") in {
            "split_pdf_info", "split_pdf_preview", "split_pdf_apply"
        }:
            from .split_pdf import SplitRefusal
            result = {"ok": False,
                      "error": str(exc) if isinstance(exc, SplitRefusal)
                      else "SPLIT_OPERATION_REFUSED: The PDF could not be split safely."}
        else:
            result = {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "trace": traceback.format_exc(limit=8),
            }
    _write_result(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
