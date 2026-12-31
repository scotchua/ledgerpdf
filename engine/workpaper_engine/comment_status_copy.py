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

from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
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
IMPORTED_REVIEW_KEY = Name("/LedgerPDFImportedReview")
LEDGERPDF_DECISION_KEY = Name("/LedgerPDFReviewDecision")
# Note (XF-7): These PDF dictionary markers are provenance records, NOT cryptographic proof.
# A PDF edited outside LedgerPDF can strip or forge either marker.
MAX_FIELD_DEPTH = 64
MAX_FIELD_NODES = 10_000
# Writers may include a zero offset after Z or an apostrophe after offset hours alone.
PDF_DATE_RE = re.compile(
    r"(?:D:)?([0-9]{4})([0-9]{2})?([0-9]{2})?([0-9]{2})?([0-9]{2})?([0-9]{2})?"
    r"(?:Z(?:00'00'?)?|([+-])([0-9]{2})(?:'|'?([0-9]{2})'?)?)?"
)


class CommentStatusRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"STATUS_{code}: {message}")


def _read_imported_review_marker(annot: Dictionary) -> tuple[bool, str | None]:
    marker = annot.get(IMPORTED_REVIEW_KEY)
    if not isinstance(marker, Dictionary):
        return False, None
    if marker.get("/Origin") != Name("/XFDF"):
        return False, None
    by = marker.get("/ImportedBy")
    if by == Name("/Person"):
        return True, "person"
    if by == Name("/Agent"):
        return True, "agent"
    return False, None


def _read_decision_origin(annot: Dictionary) -> tuple[str, bool, str | None, str | None]:
    """Return (origin, imported, importedBy, recordedBy) from durable provenance markers.

    Origins:
    - "imported": arrived via XFDF import (marker written from caller actor_kind).
    - "ledgerpdf": recorded directly by LedgerPDF set_comment_status_copy.
    - "unknown": neither marker present (e.g., Acrobat or older LedgerPDF), or both present.
    """
    has_imp = IMPORTED_REVIEW_KEY in annot
    has_lpdf = LEDGERPDF_DECISION_KEY in annot
    if has_imp and has_lpdf:
        return "unknown", False, None, None
    if has_imp:
        imp, imp_by = _read_imported_review_marker(annot)
        if imp and imp_by is not None:
            return "imported", True, imp_by, None
        return "unknown", False, None, None
    if has_lpdf:
        marker = annot.get(LEDGERPDF_DECISION_KEY)
        if isinstance(marker, Dictionary) and marker.get("/Origin") == Name("/LedgerPDF"):
            by = marker.get("/RecordedBy")
            if by == Name("/Person"):
                return "ledgerpdf", False, None, "person"
            if by == Name("/Agent"):
                return "ledgerpdf", False, None, "agent"
        return "unknown", False, None, None
    return "unknown", False, None, None


def has_signature(pdf: pikepdf.Pdf) -> bool:
    """Whether rewriting this PDF could break a signature, or remove the place for one.

    Broader than `has_signed_field`: it also finds signature boxes on a page and
    signature records that no form field leads to.
    """
    if has_signed_field(pdf):
        return True
    for page in pdf.pages:
        for annot in page.obj.get("/Annots", []):
            if (isinstance(annot, Dictionary) and annot.get("/Subtype") == pikepdf.Name.Widget and
                    annot.get("/FT") == pikepdf.Name.Sig):
                return True
    return any(isinstance(obj, (Dictionary, pikepdf.Stream)) and
               ("/ByteRange" in obj or obj.get("/Type") == pikepdf.Name.Sig) for obj in pdf.objects)


def has_signed_field(pdf: pikepdf.Pdf) -> bool:
    """Detect /Perms, SigFlags append-only bit (2), and signed fields anywhere in /AcroForm tree.

    Breaks cycles safely, bounds traversal depth and node count (failing closed),
    and leaves SigFlags==1 with only unsigned signature placeholders (no non-null /V) unblocked.
    """
    if "/Perms" in pdf.Root and pdf.Root.get("/Perms") is not None:
        return True
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    sig_flags = acro.get("/SigFlags")
    if isinstance(sig_flags, int) and not isinstance(sig_flags, bool) and (sig_flags & 2):
        return True
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False

    stack: list[tuple[Any, Any, bool, int]] = [(f, None, False, 0) for f in fields]
    visited: set[tuple[tuple[int, int] | int, str, bool]] = set()
    seen_nodes = 0

    while stack:
        node, inh_ft, inh_has_v, depth = stack.pop()
        if depth > MAX_FIELD_DEPTH:
            return True
        if not isinstance(node, Dictionary):
            continue
        seen_nodes += 1
        if seen_nodes > MAX_FIELD_NODES:
            return True

        ft = node.get("/FT") if "/FT" in node else inh_ft
        if "/V" in node:
            val = node.get("/V")
            has_v = val is not None
        else:
            has_v = inh_has_v

        ft_key = str(ft) if ft is not None else ""
        node_key: tuple[int, int] | int = node.objgen if node.objgen != (0, 0) else id(node)
        state_key = (node_key, ft_key, has_v)
        if state_key in visited:
            continue
        visited.add(state_key)

        if ft == Name("/Sig") and has_v:
            return True

        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for kid in kids:
                stack.append((kid, ft, has_v, depth + 1))

    return False


_is_signed = has_signed_field


def _pdf_date_now() -> str:
    return datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")


def _pdf_date_timestamp(date: str) -> float | None:
    match = PDF_DATE_RE.fullmatch(date.rstrip())
    if match is None:
        return None
    year, month, day, hour, minute, second, sign, offset_hour, offset_minute = match.groups()
    offset_hours = int(offset_hour or "0")
    offset_minutes = int(offset_minute or "0")
    if offset_hours > 23 or offset_minutes > 59:
        return None
    offset = timedelta(hours=offset_hours, minutes=offset_minutes)
    if sign == "-":
        offset = -offset
    try:
        # Use the PDF defaults for missing date components and UTC when the
        # source omits its zone, so ordering is independent of the host time zone.
        return datetime(
            int(year), int(month or "1"), int(day or "1"),
            int(hour or "0"), int(minute or "0"), int(second or "0"),
            tzinfo=timezone(offset),
        ).timestamp()
    except ValueError:
        return None


def _indirect_annotation_slots(pdf: pikepdf.Pdf) -> Iterator[tuple[int, int, Dictionary]]:
    for page_index, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for slot, annot in enumerate(annots):
                if isinstance(annot, Dictionary) and annot.objgen != (0, 0):
                    yield page_index, slot, annot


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

    by_parent: dict[str, list[dict[str, Any]]] = {}
    latest: dict[str, tuple[tuple[bool, float, int, int], str, dict[str, Any]]] = {}
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise CommentStatusRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        locations: dict[tuple[int, int], list[tuple[int, int, str]]] = defaultdict(list)
        name_counts: Counter[str] = Counter()
        for p_idx, slot, annot in _indirect_annotation_slots(pdf):
            name = str(annot.get("/NM", ""))
            if name:
                name_counts[name] += 1
            locations[annot.objgen].append((p_idx, slot, name))

        parent_keys: dict[tuple[int, int], str] = {}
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
                reply_location = f"Review reply on page {p_idx + 1}, annotation {slot + 1}"
                irt = annot.get("/IRT")
                if not isinstance(irt, Dictionary) or irt.objgen == (0, 0):
                    raise CommentStatusRefusal(
                        "PARENT_NOT_FOUND", f"{reply_location} has no indirect parent."
                    )
                matches = locations.get(irt.objgen, [])
                if not matches:
                    raise CommentStatusRefusal(
                        "PARENT_NOT_FOUND", f"{reply_location}: parent is absent from page annotations."
                    )
                if len(matches) > 1:
                    raise CommentStatusRefusal(
                        "PARENT_AMBIGUOUS", f"{reply_location}: parent occurs in multiple annotation slots."
                    )
                parent_page, parent_slot, parent_name = matches[0]
                parent_id = _identity(digest, parent_page, parent_slot, irt.objgen)
                if irt.objgen not in parent_keys:
                    if parent_name and name_counts[parent_name] == 1:
                        key = parent_name
                    else:
                        key = f"comment:{parent_id}" if parent_name else f"obj:{irt.objgen[0]}:{irt.objgen[1]}"
                        while key in name_counts:
                            key = f"comment:{key}"
                    parent_keys[irt.objgen] = key
                parent_key = parent_keys[irt.objgen]
                raw_date = annot.get("/M", "")
                date = str(raw_date)
                origin, imported, imported_by, recorded_by = _read_decision_origin(annot)
                entry = {
                    "pageIndex": p_idx,
                    "slot": slot,
                    "parentName": parent_name or f"obj:{irt.objgen[0]}:{irt.objgen[1]}",
                    "parentId": parent_id,
                    "parentPageIndex": parent_page,
                    "parentSlot": parent_slot,
                    "name": str(annot.get("/NM", "")),
                    "stateModel": model,
                    "state": state,
                    "author": str(annot.get("/T", "")),
                    "date": date,
                    "contents": str(annot.get("/Contents", "")),
                    "origin": origin,
                    "imported": imported,
                    "importedBy": imported_by,
                    "recordedBy": recorded_by,
                }
                by_parent.setdefault(parent_key, []).append(entry)

                timestamp = _pdf_date_timestamp(date) if isinstance(raw_date, pikepdf.String) else None
                # Valid dates outrank unusable dates. Keep the original PDF
                # traversal rule for ties and for histories without usable dates.
                order = (timestamp is not None, timestamp or 0.0, p_idx, slot)
                if parent_key not in latest or order > latest[parent_key][0]:
                    latest[parent_key] = (
                        order,
                        state,
                        {
                            "state": state,
                            "origin": origin,
                            "imported": imported,
                            "importedBy": imported_by,
                            "recordedBy": recorded_by,
                            "author": entry["author"],
                            "date": date,
                        },
                    )

    return {
        "source_sha256": digest,
        "latestStatusByParent": {key: state for key, (_, state, _) in latest.items()},
        "latestStatusMetaByParent": {key: meta for key, (_, _, meta) in latest.items()},
        "historyByParent": by_parent,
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
        elif parent_id is None and isinstance(parent_name, str) and parent_name:
            matches = [
                cand for cand in annots
                if isinstance(cand, Dictionary) and cand.objgen != (0, 0)
                and str(cand.get("/NM", "")) == parent_name
            ]
            if len(matches) == 1:
                (parent_obj,) = matches

        if parent_obj is None or (
            parent_name is not None and str(parent_obj.get("/NM", "")) != parent_name
        ):
            raise CommentStatusRefusal("PARENT_NOT_FOUND", "Target comment could not be uniquely located on that page.")

        # An exact ID selects a slot, but the reply can only reference the object.
        parent_object_id = parent_obj.objgen
        parent_slots = [
            slot for _, slot, annot in _indirect_annotation_slots(pdf)
            if annot.objgen == parent_object_id
        ]
        if len(parent_slots) != 1:
            raise CommentStatusRefusal("PARENT_NOT_FOUND", "Target comment is placed in multiple annotation slots.")

        # Preserve the exact names that an XFDF export of the source assigns for
        # all unnamed supported annotations (including unrelated siblings and
        # unnamed replies), failing safely before any mutation on ambiguity/collision.
        from .xfdf_exchange import XfdfRefusal, _plan_unnamed_supported_identities

        try:
            planned_names = _plan_unnamed_supported_identities(
                pdf,
                digest,
                extra_objgens={parent_object_id},
            )
        except XfdfRefusal as exc:
            detail = str(exc).split(": ", 1)[-1]
            raise CommentStatusRefusal("IDENTITY_CONFLICT", detail) from None

        reserved_on_page = {
            str(annot.get("/NM", ""))
            for annot in annots
            if isinstance(annot, Dictionary) and str(annot.get("/NM", "")).strip()
        } | {
            synthesized_nm for _, p_idx, synthesized_nm in planned_names if p_idx == page_index
        }
        for annot, _, synthesized_nm in planned_names:
            annot[Name("/NM")] = synthesized_nm
        p_nm = str(parent_obj["/NM"])

        rect = parent_obj.get("/Rect")
        reply_rect = Array([float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])]) if isinstance(rect, Array) and len(rect) == 4 else Array([0, 0, 20, 20])
        now_str = _pdf_date_now()
        nm = f"lpdf-status-{uuid4().hex[:20]}"
        while nm in reserved_on_page:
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
        status_annot[LEDGERPDF_DECISION_KEY] = Dictionary(
            Origin=Name("/LedgerPDF"),
            RecordedBy=Name("/Agent" if actor_kind == "agent" else "/Person"),
        )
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
