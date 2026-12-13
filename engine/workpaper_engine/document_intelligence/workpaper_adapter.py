"""Milestone 14: Evidence-Linked Extraction & Accounting Workpaper Adapter.

Bridges Document Intelligence outputs (tables, exact Decimal amounts, financial
discrepancies) into LedgerPDF workpaper artifacts without modifying existing
shared binder files:
- Calculator Tapes (with exact Decimal arithmetic + undo/redo)
- Reconciliations (extracted PDF amounts vs book/ledger amounts)
- Review Exceptions (STRICT RULE: never silently closes existing open exceptions!)
- Evidence-linked `.xlsx` workpaper workbook with binder/source/page/rect/attribution IDs.
"""

from __future__ import annotations

import copy
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill

from . import DocumentIntelligenceError
from .export_excel import sanitize_excel_text
from .financial import FinancialDiscrepancy, parse_financial_amount
from .ir import SourceRef
from .tables import ExtractedTable


@dataclass(frozen=True)
class EvidenceAttribution:
    attribution_id: str
    binder_id: str
    source_id: str
    file_sha256: str
    page_index: int
    page_number: int
    rect: list[float]  # Normalized [x0, y0, x1, y1]
    provenance: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "attributionId": self.attribution_id,
            "binderId": self.binder_id,
            "sourceId": self.source_id,
            "fileSha256": self.file_sha256,
            "pageIndex": self.page_index,
            "pageNumber": self.page_number,
            "rect": self.rect,
            "provenance": self.provenance,
            "confidence": round(self.confidence, 4),
        }


@dataclass
class WorkpaperTapeItem:
    item_id: str
    label: str
    amount: Decimal
    attribution: EvidenceAttribution | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "itemId": self.item_id,
            "label": self.label,
            "amount": str(self.amount),
            "attribution": self.attribution.to_dict() if self.attribution else None,
        }


@dataclass
class WorkpaperTape:
    tape_id: str
    title: str
    binder_id: str
    source_id: str
    items: list[WorkpaperTapeItem]
    target_total: Decimal | None = None
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def computed_total(self) -> Decimal:
        return sum((it.amount for it in self.items), Decimal("0"))

    @property
    def variance(self) -> Decimal | None:
        if self.target_total is None:
            return None
        return self.target_total - self.computed_total

    def to_dict(self) -> dict[str, Any]:
        return {
            "tapeId": self.tape_id,
            "title": self.title,
            "binderId": self.binder_id,
            "sourceId": self.source_id,
            "computedTotal": str(self.computed_total),
            "targetTotal": str(self.target_total) if self.target_total is not None else None,
            "variance": str(self.variance) if self.variance is not None else None,
            "createdUtc": self.created_utc,
            "items": [i.to_dict() for i in self.items],
        }


@dataclass
class WorkpaperReconciliation:
    recon_id: str
    title: str
    binder_id: str
    source_id: str
    extracted_amount: Decimal
    book_amount: Decimal
    attribution: EvidenceAttribution | None = None
    notes: str = ""

    @property
    def difference(self) -> Decimal:
        return self.extracted_amount - self.book_amount

    def to_dict(self) -> dict[str, Any]:
        return {
            "reconId": self.recon_id,
            "title": self.title,
            "binderId": self.binder_id,
            "sourceId": self.source_id,
            "extractedAmount": str(self.extracted_amount),
            "bookAmount": str(self.book_amount),
            "difference": str(self.difference),
            "reconciled": self.difference == Decimal("0"),
            "notes": self.notes,
            "attribution": self.attribution.to_dict() if self.attribution else None,
        }


@dataclass
class WorkpaperException:
    exception_id: str
    binder_id: str
    source_id: str
    check_type: str
    severity: str
    summary: str
    expected_amount: Decimal | None
    observed_amount: Decimal | None
    difference: Decimal | None
    status: str = "open"  # "open" | "reviewed" | "resolved" — NEVER silently closed by re-extraction!
    attributions: list[EvidenceAttribution] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "exceptionId": self.exception_id,
            "binderId": self.binder_id,
            "sourceId": self.source_id,
            "checkType": self.check_type,
            "severity": self.severity,
            "summary": self.summary,
            "expectedAmount": str(self.expected_amount) if self.expected_amount is not None else None,
            "observedAmount": str(self.observed_amount) if self.observed_amount is not None else None,
            "difference": str(self.difference) if self.difference is not None else None,
            "status": self.status,
            "attributions": [a.to_dict() for a in self.attributions],
        }


def _attribution_from_ref(ref: SourceRef | None, binder_id: str, source_id: str) -> EvidenceAttribution | None:
    if ref is None:
        return None
    return EvidenceAttribution(
        attribution_id=f"attr_{uuid.uuid4().hex[:10]}",
        binder_id=binder_id,
        source_id=source_id,
        file_sha256=ref.file_sha256,
        page_index=ref.page_index,
        page_number=ref.page_number,
        rect=ref.box.to_list(),
        provenance=ref.provenance,
        confidence=ref.confidence,
    )


class WorkpaperSession:
    """Isolated, undoable workpaper adapter preserving evidence attribution & open exceptions."""

    def __init__(self, binder_id: str, source_id: str) -> None:
        self.binder_id = binder_id
        self.source_id = source_id
        self.tapes: list[WorkpaperTape] = []
        self.reconciliations: list[WorkpaperReconciliation] = []
        self.exceptions: list[WorkpaperException] = []
        self._undo_stack: list[tuple[list[WorkpaperTape], list[WorkpaperReconciliation], list[WorkpaperException]]] = []
        self._redo_stack: list[tuple[list[WorkpaperTape], list[WorkpaperReconciliation], list[WorkpaperException]]] = []

    def _snapshot(self) -> None:
        self._undo_stack.append((copy.deepcopy(self.tapes), copy.deepcopy(self.reconciliations), copy.deepcopy(self.exceptions)))
        self._redo_stack.clear()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append((copy.deepcopy(self.tapes), copy.deepcopy(self.reconciliations), copy.deepcopy(self.exceptions)))
        self.tapes, self.reconciliations, self.exceptions = self._undo_stack.pop()
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append((copy.deepcopy(self.tapes), copy.deepcopy(self.reconciliations), copy.deepcopy(self.exceptions)))
        self.tapes, self.reconciliations, self.exceptions = self._redo_stack.pop()
        return True

    def create_tape_from_table_column(
        self,
        table: ExtractedTable,
        col_index: int,
        *,
        title: str | None = None,
        label_col: int = 0,
    ) -> WorkpaperTape:
        if not (0 <= col_index < table.col_count):
            raise DocumentIntelligenceError("INVALID_COLUMN", f"Column {col_index} out of bounds.")
        self._snapshot()
        items: list[WorkpaperTapeItem] = []
        target_total: Decimal | None = None

        for r in range(table.row_count):
            if r in table.header_rows:
                continue
            val_cell = table.cell_at(r, col_index)
            lbl_cell = table.cell_at(r, label_col)
            if val_cell is None or not val_cell.text.strip():
                continue
            pa = parse_financial_amount(val_cell.text)
            if pa.amount is None or pa.state not in ("verified_positive", "verified_negative", "verified_zero"):
                continue
            lbl = lbl_cell.text.strip() if lbl_cell else f"Row {r + 1}"
            if val_cell.row_role == "grand_total":
                target_total = pa.amount
            elif val_cell.row_role != "subtotal":
                items.append(
                    WorkpaperTapeItem(
                        item_id=f"ti_{uuid.uuid4().hex[:8]}",
                        label=lbl,
                        amount=pa.amount,
                        attribution=_attribution_from_ref(val_cell.source_ref, self.binder_id, self.source_id),
                    )
                )

        hdr_cell = table.cell_at(table.header_rows[0], col_index) if table.header_rows else None
        tape_title = title or f"Footing Tape — {(hdr_cell.text.strip() if hdr_cell else f'Col {col_index + 1}')}"
        tape = WorkpaperTape(
            tape_id=f"tape_{uuid.uuid4().hex[:8]}",
            title=tape_title,
            binder_id=self.binder_id,
            source_id=self.source_id,
            items=items,
            target_total=target_total,
        )
        self.tapes.append(tape)
        return tape

    def add_reconciliation(
        self,
        title: str,
        extracted_amount: Decimal,
        book_amount: Decimal,
        *,
        source_ref: SourceRef | None = None,
        notes: str = "",
    ) -> WorkpaperReconciliation:
        self._snapshot()
        rec = WorkpaperReconciliation(
            recon_id=f"rec_{uuid.uuid4().hex[:8]}",
            title=title,
            binder_id=self.binder_id,
            source_id=self.source_id,
            extracted_amount=extracted_amount,
            book_amount=book_amount,
            attribution=_attribution_from_ref(source_ref, self.binder_id, self.source_id),
            notes=notes,
        )
        self.reconciliations.append(rec)
        return rec

    def sync_exceptions(self, discrepancies: list[FinancialDiscrepancy]) -> list[WorkpaperException]:
        """Add new review exceptions WITHOUT EVER silently closing existing open exceptions."""
        self._snapshot()
        existing_sigs = {(e.check_type, e.summary) for e in self.exceptions}
        added: list[WorkpaperException] = []
        for d in discrepancies:
            sig = (d.check_type, d.summary)
            if sig in existing_sigs:
                continue
            attrs = [
                a for a in (_attribution_from_ref(sr, self.binder_id, self.source_id) for sr in d.source_refs)
                if a is not None
            ]
            exc = WorkpaperException(
                exception_id=f"exc_{uuid.uuid4().hex[:8]}",
                binder_id=self.binder_id,
                source_id=self.source_id,
                check_type=d.check_type,
                severity=d.severity,
                summary=d.summary,
                expected_amount=d.expected_amount,
                observed_amount=d.observed_amount,
                difference=d.difference,
                status="open",
                attributions=attrs,
            )
            self.exceptions.append(exc)
            existing_sigs.add(sig)
            added.append(exc)
        return added

    def export_workpaper_excel(self, output_xlsx: str | Path) -> Path:
        """Export an evidence-linked accounting workpaper `.xlsx` with full attribution IDs."""
        wb = openpyxl.Workbook()
        hdr_fill = PatternFill("solid", fgColor="1E293B")
        hdr_font = Font(bold=True, color="FFFFFF")

        ws_tapes = wb.active
        ws_tapes.title = "Calculator_Tapes"
        t_headers = ["Tape ID", "Title", "Label", "Amount", "Computed Total", "Target Total", "Variance", "Attribution ID", "Page", "Rect"]
        for ci, h in enumerate(t_headers, start=1):
            c = ws_tapes.cell(row=1, column=ci, value=h)
            c.font = hdr_font
            c.fill = hdr_fill
        r = 2
        for tp in self.tapes:
            for it in tp.items:
                ws_tapes.cell(row=r, column=1, value=tp.tape_id)
                ws_tapes.cell(row=r, column=2, value=sanitize_excel_text(tp.title))
                ws_tapes.cell(row=r, column=3, value=sanitize_excel_text(it.label))
                ws_tapes.cell(row=r, column=4, value=float(it.amount)).number_format = "#,##0.00;(#,##0.00);\"-\""
                ws_tapes.cell(row=r, column=5, value=float(tp.computed_total)).number_format = "#,##0.00;(#,##0.00);\"-\""
                if tp.target_total is not None:
                    ws_tapes.cell(row=r, column=6, value=float(tp.target_total)).number_format = "#,##0.00;(#,##0.00);\"-\""
                if tp.variance is not None:
                    ws_tapes.cell(row=r, column=7, value=float(tp.variance)).number_format = "#,##0.00;(#,##0.00);\"-\""
                if it.attribution:
                    ws_tapes.cell(row=r, column=8, value=it.attribution.attribution_id)
                    ws_tapes.cell(row=r, column=9, value=it.attribution.page_number)
                    ws_tapes.cell(row=r, column=10, value=str(it.attribution.rect))
                r += 1

        ws_rec = wb.create_sheet("Reconciliations")
        r_headers = ["Recon ID", "Title", "Extracted", "Book", "Difference", "Reconciled", "Attribution ID", "Notes"]
        for ci, h in enumerate(r_headers, start=1):
            c = ws_rec.cell(row=1, column=ci, value=h)
            c.font = hdr_font
            c.fill = hdr_fill
        for ri, rc in enumerate(self.reconciliations, start=2):
            ws_rec.cell(row=ri, column=1, value=rc.recon_id)
            ws_rec.cell(row=ri, column=2, value=sanitize_excel_text(rc.title))
            ws_rec.cell(row=ri, column=3, value=float(rc.extracted_amount)).number_format = "#,##0.00;(#,##0.00);\"-\""
            ws_rec.cell(row=ri, column=4, value=float(rc.book_amount)).number_format = "#,##0.00;(#,##0.00);\"-\""
            ws_rec.cell(row=ri, column=5, value=float(rc.difference)).number_format = "#,##0.00;(#,##0.00);\"-\""
            ws_rec.cell(row=ri, column=6, value="YES" if rc.difference == Decimal("0") else "NO")
            ws_rec.cell(row=ri, column=7, value=rc.attribution.attribution_id if rc.attribution else "")
            ws_rec.cell(row=ri, column=8, value=sanitize_excel_text(rc.notes))

        ws_exc = wb.create_sheet("Review_Exceptions")
        e_headers = ["Exception ID", "Binder ID", "Source ID", "Check Type", "Severity", "Status", "Expected", "Observed", "Difference", "Summary"]
        for ci, h in enumerate(e_headers, start=1):
            c = ws_exc.cell(row=1, column=ci, value=h)
            c.font = hdr_font
            c.fill = hdr_fill
        for ri, ex in enumerate(self.exceptions, start=2):
            vals = [
                ex.exception_id, ex.binder_id, ex.source_id, ex.check_type, ex.severity, ex.status,
                str(ex.expected_amount) if ex.expected_amount is not None else "",
                str(ex.observed_amount) if ex.observed_amount is not None else "",
                str(ex.difference) if ex.difference is not None else "",
                sanitize_excel_text(ex.summary),
            ]
            for ci, v in enumerate(vals, start=1):
                ws_exc.cell(row=ri, column=ci, value=v)

        out = Path(output_xlsx)
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf_wp_", suffix=".xlsx", dir=str(out.parent))
        os.close(fd)
        try:
            wb.save(tmp)
            os.replace(tmp, str(out))
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return out
