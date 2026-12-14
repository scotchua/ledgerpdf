"""Milestone 13: Intelligent Multi-Document Separation & Packet Organization.

Evaluates 13 boundary cues across multi-document packets (blank separator pages,
title changes, form IDs, page resets, barcode/patch-code cues, orientation
shifts, layout shifts, institution/account/date/header changes, tax form starts,
and continuation suppression), supports interactive reviewer group management
(confirm, move boundary, merge, split, rename, reorder, recoverable blank-page
exclusion), and produces bookmarked PDFs, split PDFs, organized folders, and
JSON/CSV document inventories without ever modifying the original packet.
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter

from . import DocumentIntelligenceError
from .analyzer import AnalysisOptions, analyze_pdf
from .financial import classify_financial_document, parse_date_string
from .ir import DocumentModel, PageModel
from .tax_forms import recognize_tax_form_text

BOUNDARY_CUES: tuple[str, ...] = (
    "blank_separator_page",
    "document_title_change",
    "form_id_change",
    "page_number_reset",
    "barcode_or_qr_cue",
    "orientation_shift",
    "layout_structure_shift",
    "institution_change",
    "account_number_change",
    "statement_date_change",
    "header_footer_change",
    "tax_form_boundary",
    "continuation_suppression",
)

_PAGE_RESET_RE = re.compile(r"\bPage\s+1(?:\s+of\s+\d+)?\b", re.I)
_CONTINUATION_RE = re.compile(r"\b(?:continued|cont\.|page\s+[2-9]\d*\s+of\s+\d+)\b", re.I)
_ACCOUNT_ID_RE = re.compile(r"\b(?:Account|Acct)\.?\s*(?:No\.?|Number|#)?\s*[:#]?\s*([X\*\d\-]{4,16})\b", re.I)
_INSTITUTION_RE = re.compile(
    r"\b([A-Z][A-Za-z& ]{2,30}(?:Bank|Credit Union|Trust|Financial|Investments|Brokerage|LLC|Inc\.|Corp\.))\b"
)
_BARCODE_CUE_RE = re.compile(r"\b(?:PATCH[- ]?T|SEPARATOR\s+SHEET|BARCODE|DOC[- ]?SEP)\b", re.I)


@dataclass
class PageBoundarySignal:
    page_index: int
    is_blank: bool
    boundary_score: float
    start_new_document: bool
    cues_fired: list[str]
    detected_title: str
    detected_category: str


@dataclass
class DocumentGroup:
    group_id: str
    title: str
    category: str
    page_indices: list[int]  # 0-based physical indices into original PDF
    excluded_blank_pages: list[int] = field(default_factory=list)  # Always recoverable!
    confirmed: bool = False
    boundary_cues: list[str] = field(default_factory=list)
    tax_year: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "groupId": self.group_id,
            "title": self.title,
            "category": self.category,
            "taxYear": self.tax_year,
            "pageIndices": self.page_indices,
            "pageNumbers": [i + 1 for i in self.page_indices],
            "excludedBlankPages": self.excluded_blank_pages,
            "confirmed": self.confirmed,
            "boundaryCues": self.boundary_cues,
        }


@dataclass
class DuplicatePageMatch:
    page_index: int
    duplicate_of_page_index: int
    text_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "pageIndex": self.page_index,
            "pageNumber": self.page_index + 1,
            "duplicateOfPageIndex": self.duplicate_of_page_index,
            "duplicateOfPageNumber": self.duplicate_of_page_index + 1,
            "textSha256": self.text_sha256[:16],
        }


@dataclass
class SeparationResult:
    source_path: str
    file_sha256: str
    total_pages: int
    signals: list[PageBoundarySignal]
    groups: list[DocumentGroup]
    duplicate_pages: list[DuplicatePageMatch] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sourcePath": self.source_path,
            "fileSha256": self.file_sha256,
            "totalPages": self.total_pages,
            "groupCount": len(self.groups),
            "duplicatePageCount": len(self.duplicate_pages),
            "duplicatePages": [d.to_dict() for d in self.duplicate_pages],
            "groups": [g.to_dict() for g in self.groups],
            "signals": [
                {
                    "pageIndex": s.page_index,
                    "isBlank": s.is_blank,
                    "boundaryScore": round(s.boundary_score, 3),
                    "startNewDocument": s.start_new_document,
                    "cuesFired": s.cues_fired,
                    "detectedTitle": s.detected_title,
                    "detectedCategory": s.detected_category,
                }
                for s in self.signals
            ],
        }


def _page_signature(page: PageModel) -> dict[str, Any]:
    lines_txt = [ln.text.strip() for ln in page.lines if ln.text.strip()]
    full_txt = "\n".join(lines_txt)
    top_lines = [ln.text.strip() for ln in page.lines if ln.box.y0 <= 0.22 and ln.text.strip()]
    top_title = top_lines[0] if top_lines else (lines_txt[0] if lines_txt else "")
    hdr_txt = " | ".join(h.text.strip() for h in page.headers if h.text.strip())

    is_blank = (len(page.words) <= 2 and len(page.images) == 0) or bool(re.fullmatch(r"\s*(?:this\s+page\s+intentionally\s+left\s+blank)?\s*", full_txt, re.I))
    tax_res = recognize_tax_form_text(full_txt)
    fin_res = classify_financial_document(full_txt)
    acct_m = _ACCOUNT_ID_RE.search(full_txt)
    inst_m = _INSTITUTION_RE.search(full_txt)
    dt = parse_date_string("\n".join(top_lines) or full_txt[:300])

    # Barcode / separator cue (text token OR tight horizontal-bar vector cluster)
    has_barcode = bool(_BARCODE_CUE_RE.search(full_txt)) or (
        len([v for v in page.vectors if v.kind in ("line", "rect") and v.box.width < 0.02 and 0.03 <= v.box.height <= 0.15]) >= 12
    )

    category = tax_res.form_type or (fin_res.primary_type if fin_res.confidence >= 0.45 else "general_document")
    import hashlib
    norm_txt = re.sub(r"\s+", " ", full_txt).strip().lower()
    text_sha = hashlib.sha256(norm_txt.encode("utf-8")).hexdigest() if len(norm_txt) >= 24 else ""
    return {
        "is_blank": is_blank,
        "full_text": full_txt,
        "text_sha256": text_sha,
        "top_title": top_title,
        "header": hdr_txt,
        "tax_form": tax_res.form_type,
        "tax_year": tax_res.tax_year,
        "fin_type": fin_res.primary_type if fin_res.confidence >= 0.45 else None,
        "category": category,
        "account": acct_m.group(1) if acct_m else None,
        "institution": inst_m.group(1).strip() if inst_m else None,
        "date": dt,
        "orientation": page.classification.orientation,
        "columns": page.classification.estimated_columns,
        "has_page1": bool(_PAGE_RESET_RE.search(full_txt)),
        "has_continuation": bool(_CONTINUATION_RE.search(full_txt)),
        "has_barcode": has_barcode,
    }


def detect_document_boundaries(
    pdf_path: str | Path,
    *,
    doc_model: DocumentModel | None = None,
) -> SeparationResult:
    """Detect logical document boundaries inside a multi-document PDF packet."""
    path = Path(pdf_path)
    model = doc_model or analyze_pdf(str(path), options=AnalysisOptions(detect_handwriting=False))

    sigs = [_page_signature(p) for p in model.pages]
    signals: list[PageBoundarySignal] = []
    groups: list[DocumentGroup] = []
    pending_blanks: list[int] = []
    seen_text_hash: dict[str, int] = {}
    duplicate_pages: list[DuplicatePageMatch] = []

    for i, sig in enumerate(sigs):
        cues: list[str] = []
        score = 0.0

        if sig["text_sha256"]:
            if sig["text_sha256"] in seen_text_hash:
                duplicate_pages.append(
                    DuplicatePageMatch(
                        page_index=i,
                        duplicate_of_page_index=seen_text_hash[sig["text_sha256"]],
                        text_sha256=sig["text_sha256"],
                    )
                )
            else:
                seen_text_hash[sig["text_sha256"]] = i

        if sig["is_blank"]:
            cues.append("blank_separator_page")
            signals.append(PageBoundarySignal(i, True, 1.0, False, cues, "Blank Separator", "blank"))
            pending_blanks.append(i)
            continue

        if sig["has_barcode"] and len(model.pages[i].words) < 12:
            cues.append("barcode_or_qr_cue")
            signals.append(PageBoundarySignal(i, True, 1.0, False, cues, "Barcode Separator", "separator"))
            pending_blanks.append(i)
            continue

        if i == 0 or not groups:
            cues.append("document_title_change")
            if sig["tax_form"]:
                cues.append("tax_form_boundary")
            signals.append(PageBoundarySignal(i, False, 1.0, True, cues, sig["top_title"] or f"Document {len(groups) + 1}", sig["category"]))
            groups.append(
                DocumentGroup(
                    group_id=f"doc_{len(groups) + 1:03d}",
                    title=sig["top_title"] or f"Document {len(groups) + 1}",
                    category=sig["category"],
                    page_indices=[i],
                    excluded_blank_pages=list(pending_blanks),
                    boundary_cues=cues,
                    tax_year=sig["tax_year"],
                )
            )
            pending_blanks.clear()
            continue

        prev_idx = groups[-1].page_indices[-1]
        prev = sigs[prev_idx]

        if pending_blanks:
            cues.append("blank_separator_page")
            score += 0.90
        if sig["has_page1"]:
            cues.append("page_number_reset")
            score += 0.65
        if sig["tax_form"] and sig["tax_form"] != prev["tax_form"]:
            cues.append("tax_form_boundary")
            cues.append("form_id_change")
            score += 0.85
        elif sig["fin_type"] and sig["fin_type"] != prev["fin_type"]:
            cues.append("form_id_change")
            score += 0.65
        if sig["has_barcode"]:
            cues.append("barcode_or_qr_cue")
            score += 0.70
        if sig["institution"] and prev["institution"] and sig["institution"].lower() != prev["institution"].lower():
            cues.append("institution_change")
            score += 0.55
        if sig["account"] and prev["account"] and sig["account"] != prev["account"]:
            cues.append("account_number_change")
            score += 0.65
        if sig["date"] and prev["date"] and sig["date"] != prev["date"] and sig["has_page1"]:
            cues.append("statement_date_change")
            score += 0.40
        if sig["header"] and prev["header"] and sig["header"] != prev["header"]:
            cues.append("header_footer_change")
            score += 0.40
        if sig["orientation"] != prev["orientation"]:
            cues.append("orientation_shift")
            score += 0.30
        if sig["columns"] != prev["columns"]:
            cues.append("layout_structure_shift")
            score += 0.20
        if sig["top_title"] and prev["top_title"] and sig["top_title"].lower() != prev["top_title"].lower() and not sig["has_continuation"]:
            cues.append("document_title_change")
            score += 0.35

        if sig["has_continuation"] and not pending_blanks and not sig["has_page1"]:
            cues.append("continuation_suppression")
            score = max(0.0, score - 0.75)

        start_new = score >= 0.60
        signals.append(PageBoundarySignal(i, False, min(1.0, score), start_new, cues, sig["top_title"], sig["category"]))

        if start_new:
            groups.append(
                DocumentGroup(
                    group_id=f"doc_{len(groups) + 1:03d}",
                    title=sig["top_title"] or f"Document {len(groups) + 1}",
                    category=sig["category"],
                    page_indices=[i],
                    excluded_blank_pages=list(pending_blanks),
                    boundary_cues=cues,
                    tax_year=sig["tax_year"],
                )
            )
            pending_blanks.clear()
        else:
            groups[-1].page_indices.append(i)
            if sig["tax_year"] and not groups[-1].tax_year:
                groups[-1].tax_year = sig["tax_year"]
            if pending_blanks:
                groups[-1].excluded_blank_pages.extend(pending_blanks)
                pending_blanks.clear()

    return SeparationResult(
        source_path=str(path),
        file_sha256=model.file_sha256,
        total_pages=model.page_count,
        signals=signals,
        groups=groups,
        duplicate_pages=duplicate_pages,
    )


class SeparationReviewSession:
    """Interactive reviewer session to refine, confirm, and export separated documents."""

    def __init__(self, result: SeparationResult) -> None:
        self.result = copy.deepcopy(result)

    def confirm_group(self, group_id: str) -> DocumentGroup:
        g = self._get(group_id)
        g.confirmed = True
        return g

    def rename_group(self, group_id: str, new_title: str, new_category: str | None = None) -> DocumentGroup:
        g = self._get(group_id)
        g.title = new_title.strip() or g.title
        if new_category:
            g.category = new_category.strip()
        return g

    def merge_groups(self, first_id: str, second_id: str) -> DocumentGroup:
        g1 = self._get(first_id)
        g2 = self._get(second_id)
        g1.page_indices = sorted(g1.page_indices + g2.page_indices)
        g1.excluded_blank_pages = sorted(g1.excluded_blank_pages + g2.excluded_blank_pages)
        self.result.groups = [g for g in self.result.groups if g.group_id != second_id]
        return g1

    def split_group(self, group_id: str, split_at_page_index: int, new_title: str = "Split Document") -> DocumentGroup:
        g = self._get(group_id)
        if split_at_page_index not in g.page_indices or g.page_indices.index(split_at_page_index) == 0:
            raise DocumentIntelligenceError("INVALID_SPLIT", "Split page must be an interior page of the group.")
        pos = g.page_indices.index(split_at_page_index)
        new_pages = g.page_indices[pos:]
        g.page_indices = g.page_indices[:pos]
        new_group = DocumentGroup(
            group_id=f"doc_{len(self.result.groups) + 1:03d}_split",
            title=new_title,
            category=g.category,
            page_indices=new_pages,
            tax_year=g.tax_year,
        )
        idx = self.result.groups.index(g)
        self.result.groups.insert(idx + 1, new_group)
        return new_group

    def move_boundary(self, from_group_id: str, to_group_id: str, page_index: int) -> None:
        g_from = self._get(from_group_id)
        g_to = self._get(to_group_id)
        if page_index not in g_from.page_indices or len(g_from.page_indices) < 2:
            raise DocumentIntelligenceError("INVALID_MOVE", "Cannot move page out of group.")
        g_from.page_indices.remove(page_index)
        g_to.page_indices = sorted(g_to.page_indices + [page_index])

    def reorder_groups(self, ordered_group_ids: list[str]) -> list[DocumentGroup]:
        by_id = {g.group_id: g for g in self.result.groups}
        if set(ordered_group_ids) != set(by_id.keys()):
            raise DocumentIntelligenceError("INVALID_ORDER", "ordered_group_ids must match existing group IDs.")
        self.result.groups = [by_id[gid] for gid in ordered_group_ids]
        return self.result.groups

    def exclude_blank_page(self, group_id: str, page_index: int) -> None:
        """Exclude a blank page from export while preserving its original index for full recovery."""
        g = self._get(group_id)
        if page_index in g.page_indices:
            g.page_indices.remove(page_index)
            if page_index not in g.excluded_blank_pages:
                g.excluded_blank_pages.append(page_index)

    def restore_blank_page(self, group_id: str, page_index: int) -> None:
        g = self._get(group_id)
        if page_index in g.excluded_blank_pages:
            g.excluded_blank_pages.remove(page_index)
            g.page_indices = sorted(g.page_indices + [page_index])

    def export_bookmarked_copy(self, output_pdf: str | Path) -> Path:
        """Create a bookmarked copy of the packet without modifying the original."""
        src = Path(self.result.source_path)
        out = Path(output_pdf)
        if src.resolve() == out.resolve():
            raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original packet.")
        reader = PdfReader(str(src))
        writer = PdfWriter()
        for p in reader.pages:
            writer.add_page(p)
        for g in self.result.groups:
            if g.page_indices:
                writer.add_outline_item(title=f"{g.title} ({g.category})", page_number=g.page_indices[0])
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf_bm_", suffix=".pdf", dir=str(out.parent))
        os.close(fd)
        try:
            with open(tmp, "wb") as fh:
                writer.write(fh)
            os.replace(tmp, str(out))
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return out

    def export_split_packets(
        self,
        output_dir: str | Path,
        *,
        organize_by_category: bool = True,
        naming_template: str = "{index:03d}_{title}.pdf",
    ) -> dict[str, Any]:
        """Export individual PDFs (with configurable naming template) plus evidence-preserving JSON & CSV inventories."""
        import hashlib
        src = Path(self.result.source_path)
        out_root = Path(output_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        reader = PdfReader(str(src))
        inventory: list[dict[str, Any]] = []

        for idx, g in enumerate(self.result.groups, start=1):
            safe_cat = re.sub(r"[^A-Za-z0-9_\-]+", "_", g.category).strip("_") or "general"
            safe_title = re.sub(r"[^A-Za-z0-9_\-]+", "_", g.title).strip("_")[:40] or f"doc_{idx:03d}"
            year_str = str(g.tax_year) if g.tax_year else "undated"
            fname = naming_template.format(index=idx, category=safe_cat, year=year_str, title=safe_title)
            if not fname.lower().endswith(".pdf"):
                fname += ".pdf"
            fname = re.sub(r"[\\/]+", "_", fname)

            folder = (out_root / safe_cat) if organize_by_category else out_root
            folder.mkdir(parents=True, exist_ok=True)
            out_file = folder / fname

            writer = PdfWriter()
            for pi in g.page_indices:
                writer.add_page(reader.pages[pi])
            with out_file.open("wb") as fh:
                writer.write(fh)

            out_sha = hashlib.sha256(out_file.read_bytes()).hexdigest()
            inventory.append({
                "groupId": g.group_id,
                "title": g.title,
                "category": g.category,
                "taxYear": g.tax_year,
                "outputFile": str(out_file),
                "outputSha256": out_sha,
                "pageCount": len(g.page_indices),
                "originalPageNumbers": [p + 1 for p in g.page_indices],
                "excludedRecoverablePages": [p + 1 for p in g.excluded_blank_pages],
                "confirmed": g.confirmed,
            })

        inv_json = out_root / "document_inventory.json"
        inv_json.write_text(
            json.dumps(
                {
                    "sourcePath": self.result.source_path,
                    "sourceSha256": self.result.file_sha256,
                    "duplicatePages": [d.to_dict() for d in self.result.duplicate_pages],
                    "documents": inventory,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        inv_csv = out_root / "document_inventory.csv"
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["groupId", "title", "category", "taxYear", "outputFile", "outputSha256", "pageCount", "confirmed"])
        w.writeheader()
        for row in inventory:
            w.writerow({k: row[k] for k in w.fieldnames})
        inv_csv.write_text(buf.getvalue(), encoding="utf-8")

        return {
            "outputDir": str(out_root),
            "inventoryJson": str(inv_json),
            "inventoryCsv": str(inv_csv),
            "duplicatePages": [d.to_dict() for d in self.result.duplicate_pages],
            "documents": inventory,
        }

    def _get(self, group_id: str) -> DocumentGroup:
        for g in self.result.groups:
            if g.group_id == group_id:
                return g
        raise DocumentIntelligenceError("GROUP_NOT_FOUND", f"Unknown group_id '{group_id}'.")
