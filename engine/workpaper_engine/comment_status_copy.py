"""Native PDF review status replies (MK-04) — ISO 32000-1 §12.5.6.2.

Supports the four standard Review status values:
  - Accepted
  - Rejected
  - Cancelled
  - Completed

Each status update is written to a separate copy as a standard `/Text` annotation
with:
  - `/IRT` pointing indirectly to the parent annotation object on the same page
  - `/RT /R`
  - `/StateModel (Review)`
  - `/State (<Status>)`
  - `/NM` stable unique identifier
  - `/T` author (explicitly refusing agent impersonation of a human reviewer)
  - `/M` PDF timestamp
  - `/Contents` Acrobat-compatible status text (`<Status> set by <Author>`)
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

import pikepdf
from pikepdf import Array, Dictionary, Name

from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot
from .source_comments import _identity, _read

VALID_REVIEW_STATUSES = ("Accepted", "Rejected", "Cancelled", "Completed")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class CommentStatusRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"STATUS_{code}: {message}")


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False
    return any(
        isinstance(f, Dictionary) and f.get("/FT") == Name("/Sig") and "/V" in f
        for f in fields
    )


def _pdf_date_now() -> str:
    return datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")


def read_comment_statuses(command: dict[str, Any]) -> dict[str, Any]:
    """Read native ISO 32000-1 /StateModel (Review) status history per parent comment."""
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise CommentStatusRefusal("INVALID_PATH", "Provide a source PDF path.")
    try:
        data, digest = read_pdf_snapshot(path, operation="Read review statuses")
    except (OSError, ValueError):
        raise CommentStatusRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise CommentStatusRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before reading statuses.")

    by_parent_nm: dict[str, list[dict[str, Any]]] = {}
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise CommentStatusRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        for p_idx, page in enumerate(pdf.pages):
            annots = page.obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            for slot, annot in enumerate(annots):
                if not isinstance(annot, Dictionary):
                    continue
                if annot.get("/StateModel") is None or annot.get("/State") is None:
                    continue
                model = str(annot.get("/StateModel"))
                state = str(annot.get("/State"))
                if model != "Review":
                    continue
                irt = annot.get("/IRT")
                if not isinstance(irt, Dictionary) or irt.objgen == (0, 0):
                    continue
                parent_nm = str(irt.get("/NM", "")) or f"obj:{irt.objgen[0]}:{irt.objgen[1]}"
                entry = {
                    "pageIndex": p_idx,
                    "slot": slot,
                    "parentName": parent_nm,
                    "name": str(annot.get("/NM", "")),
                    "stateModel": model,
                    "state": state,
                    "author": str(annot.get("/T", "")),
                    "date": str(annot.get("/M", "")),
                    "contents": str(annot.get("/Contents", "")),
                }
                by_parent_nm.setdefault(parent_nm, []).append(entry)

    latest = {k: v[-1]["state"] for k, v in by_parent_nm.items() if v}
    return {
        "source_sha256": digest,
        "latestStatusByParent": latest,
        "historyByParent": by_parent_nm,
    }


def set_comment_status_copy(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    output_path = command.get("output_path")
    page_index = command.get("page_index")
    parent_id = command.get("parent_id")
    parent_name = command.get("parent_name")
    status = command.get("status")
    author = command.get("author", "Reviewer")
    actor_kind = command.get("actor_kind", "human")
    expected_sha = command.get("expected_sha256")
    note = command.get("contents")

    if not isinstance(path, str) or not path:
        raise CommentStatusRefusal("INVALID_PATH", "Provide a source PDF path.")
    if not isinstance(output_path, str) or not output_path:
        raise CommentStatusRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise CommentStatusRefusal("OVERWRITE_REFUSED", "Status update must write to a separate copy.")
    if status not in VALID_REVIEW_STATUSES:
        raise CommentStatusRefusal("INVALID_STATUS", f"Status must be one of: {', '.join(VALID_REVIEW_STATUSES)}.")
    if not isinstance(author, str) or not author.strip() or len(author) > 120:
        raise CommentStatusRefusal("INVALID_AUTHOR", "Author must be a non-empty string up to 120 characters.")
    if actor_kind == "agent" and command.get("impersonate_human", False):
        raise CommentStatusRefusal("IMPERSONATION_REFUSED", "An agent may not impersonate a human reviewer.")
    if actor_kind == "agent" and "agent" not in author.lower() and "automated" not in author.lower():
        raise CommentStatusRefusal("AGENT_ATTRIBUTION_REQUIRED", "Agent-authored status replies must clearly identify the agent.")
    if type(page_index) is not int or page_index < 0:
        raise CommentStatusRefusal("INVALID_PAGE", "Provide a valid 0-based page_index.")

    try:
        data, digest = read_pdf_snapshot(path, operation="Set comment review status")
    except (OSError, ValueError):
        raise CommentStatusRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    if expected_sha is not None and expected_sha != digest:
        raise CommentStatusRefusal("SOURCE_CHANGED", "Source PDF changed. Reload comments before setting status.")

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise CommentStatusRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise CommentStatusRefusal("SIGNED_PDF", "Signed PDFs cannot be modified when forbidden by prior signature.")
        if page_index >= len(pdf.pages):
            raise CommentStatusRefusal("INVALID_PAGE", "page_index is outside the PDF.")
        page = pdf.pages[page_index]
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            raise CommentStatusRefusal("PARENT_NOT_FOUND", "The selected page has no annotations.")

        parent_obj = None
        if isinstance(parent_id, str) and SHA256_RE.fullmatch(parent_id):
            listing = _read(data, digest, [page_index])["pages"][0]
            row = next((r for r in listing.get("rows", []) if r["id"] == parent_id), None)
            if row is not None and row["slot"] < len(annots):
                cand = annots[row["slot"]]
                if isinstance(cand, Dictionary) and cand.objgen != (0, 0):
                    if _identity(digest, page_index, row["slot"], cand.objgen) == parent_id:
                        parent_obj = cand
        elif isinstance(parent_name, str) and parent_name:
            for cand in annots:
                if isinstance(cand, Dictionary) and cand.objgen != (0, 0) and str(cand.get("/NM", "")) == parent_name:
                    parent_obj = cand
                    break

        if parent_obj is None:
            raise CommentStatusRefusal("PARENT_NOT_FOUND", "Target comment could not be uniquely located on that page.")

        # Ensure parent has a stable /NM for XFDF / Acrobat round trips
        if "/NM" not in parent_obj or not str(parent_obj["/NM"]).strip():
            parent_obj[Name("/NM")] = f"lpdf-{sha256(f'{digest}:{page_index}:{parent_obj.objgen}'.encode()).hexdigest()[:24]}"
        p_nm = str(parent_obj["/NM"])

        rect = parent_obj.get("/Rect")
        reply_rect = Array([float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])]) if isinstance(rect, Array) and len(rect) == 4 else Array([0, 0, 20, 20])
        now_str = _pdf_date_now()
        nm = f"lpdf-status-{uuid4().hex[:20]}"
        contents = str(note) if isinstance(note, str) and note.strip() else f"{status} set by {author.strip()}"

        status_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=reply_rect,
            P=page.obj,
            IRT=parent_obj,
            RT=Name("/R"),
            StateModel="Review",
            State=status,
            T=author.strip(),
            M=now_str,
            CreationDate=now_str,
            NM=nm,
            Contents=contents,
            F=28,  # Print | NoZoom | NoRotate (matches Acrobat status replies)
            Name=Name("/Comment"),
            Open=False,
        ))
        annots.append(status_annot)

        buf = BytesIO()
        pdf.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        candidate = buf.getvalue()

    def _recheck() -> None:
        _, cur = read_pdf_snapshot(path, operation="Set comment review status recheck")
        if cur != digest:
            raise CommentStatusRefusal("SOURCE_CHANGED", "Source PDF changed during status update.")

    try:
        published = publish_new_pdf(output_path, candidate, before_publish=_recheck)
    except FileExistsError:
        raise CommentStatusRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise CommentStatusRefusal("WRITE_FAILED", "Could not save status-updated PDF copy.") from None

    return {
        "source_sha256": digest,
        "output_path": published,
        "output_sha256": sha256(candidate).hexdigest(),
        "pageIndex": page_index,
        "parentName": p_nm,
        "statusAnnotationName": nm,
        "stateModel": "Review",
        "state": status,
        "author": author.strip(),
        "date": now_str,
    }
