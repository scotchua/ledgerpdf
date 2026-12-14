#!/usr/bin/env python3
"""Milestone 83: Strictly Independent Financial Ground-Truth Architecture.

CRITICAL INTEGRITY INVARIANT (AST-ENFORCED):
This module MUST NEVER import ANY production code from `workpaper_engine`!
All source records, financial calculations, document-generation instructions,
expected Decimal values, signs, reporting periods, and expected discrepancy flags
are generated independently from pure Python standard library + independent PDF
writers (ReportLab, FPDF2, and Pillow raster scans).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
from io import BytesIO
import random
from pathlib import Path
from typing import Any

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_FONT_DIR = REPO_ROOT / "tools" / "document-intelligence" / "assets" / "fonts"

# Exact Milestone 82 target quotas (25,000 pages total, >= 500,000 independent values)
CORPUS_25K_QUOTAS: tuple[tuple[str, int], ...] = (
    ("bank_statements", 4000),
    ("financial_statements", 3000),
    ("general_ledgers", 2000),
    ("trial_balances", 1500),
    ("tax_documents", 3000),
    ("brokerage_statements", 2000),
    ("invoices", 2000),
    ("receipts", 1500),
    ("payroll_reports", 1000),
    ("depreciation_schedules", 1000),
    ("loan_statements", 1000),
    ("supporting_schedules", 1000),
    ("difficult_mixed_documents", 2000),
)

FONT_FILES: dict[str, str] = {
    "proportional": "LiberationSans-Regular.ttf",
    "proportional_bold": "LiberationSans-Bold.ttf",
    "monospace": "LiberationMono-Regular.ttf",
    "monospace_bold": "LiberationMono-Bold.ttf",
    "serif": "LiberationSerif-Regular.ttf",
    "condensed": "LiberationSansNarrow-Regular.ttf",
}


@dataclass(frozen=True)
class IndependentExpectedAmount:
    record_id: str
    label: str
    raw_rendered: str
    expected_decimal: Decimal
    expected_sign: str  # positive | negative | zero
    reporting_period: str
    currency: str
    page_index: int
    row_index: int
    col_index: int
    is_total_row: bool = False
    is_deliberate_discrepancy: bool = False


@dataclass
class IndependentDocumentSpec:
    doc_id: str
    split: str  # development | validation | sealed_final
    category: str
    difficulty: str  # clean_digital | clean_scanned | moderately_degraded | difficult_scanned
    generator_engine: str  # reportlab | fpdf2 | pillow_scan
    font_role: str
    seed: int
    reporting_period: str
    currency: str
    title: str
    has_deliberate_discrepancy: bool
    discrepancy_delta: Decimal
    expected_amounts: list[IndependentExpectedAmount] = field(default_factory=list)

    def to_manifest_record(self) -> dict[str, Any]:
        return {
            "docId": self.doc_id,
            "split": self.split,
            "category": self.category,
            "difficulty": self.difficulty,
            "generatorEngine": self.generator_engine,
            "fontRole": self.font_role,
            "seed": self.seed,
            "reportingPeriod": self.reporting_period,
            "currency": self.currency,
            "hasDeliberateDiscrepancy": self.has_deliberate_discrepancy,
            "expectedValueCount": len(self.expected_amounts),
        }


def _fmt_amt(val: Decimal, currency: str = "$", use_parens: bool = True) -> str:
    abs_s = f"{abs(val):,.2f}"
    if val < 0:
        return f"({currency}{abs_s})" if use_parens else f"-{currency}{abs_s}"
    return f"{currency}{abs_s}"


def build_independent_document_spec(
    *,
    doc_id: str,
    split: str,
    category: str,
    difficulty: str,
    seed: int,
    line_count: int = 21,
) -> IndependentDocumentSpec:
    """Construct an independent accounting source record & frozen ground truth (22+ values/page -> 550k+ over 25k pages)."""
    rng = random.Random(seed)
    period = rng.choice(("FY2023", "FY2024", "FY2025", "Q4-2024"))
    currency = "$"
    font_role = rng.choice(("proportional", "monospace", "serif", "condensed"))
    if difficulty == "clean_digital":
        gen_engine = "reportlab" if (seed % 2 == 0) else "fpdf2"
    else:
        gen_engine = "pillow_scan"

    # Deliberately inject out-of-balance totals on 10% of schedules so exception detection is tested!
    deliberate_oob = (seed % 10 == 7)
    oob_delta = Decimal("250.00") if deliberate_oob else Decimal("0.00")

    expected: list[IndependentExpectedAmount] = []
    running_total = Decimal("0.00")
    for r in range(line_count):
        cents = rng.randint(1050, 9850000)
        val = (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"))
        if rng.random() < 0.22:
            val = -val
        running_total += val
        lbl = f"{category.replace('_', ' ').title()} Item {r + 1:02d}"
        raw_s = _fmt_amt(val, currency=currency, use_parens=True)
        expected.append(
            IndependentExpectedAmount(
                record_id=f"{doc_id}_r{r}",
                label=lbl,
                raw_rendered=raw_s,
                expected_decimal=val,
                expected_sign="negative" if val < 0 else ("positive" if val > 0 else "zero"),
                reporting_period=period,
                currency="USD",
                page_index=0,
                row_index=r,
                col_index=1,
            )
        )

    printed_total = running_total + oob_delta
    tot_raw = _fmt_amt(printed_total, currency=currency, use_parens=True)
    expected.append(
        IndependentExpectedAmount(
            record_id=f"{doc_id}_total",
            label="Total Schedule Balance",
            raw_rendered=tot_raw,
            expected_decimal=printed_total,
            expected_sign="negative" if printed_total < 0 else ("positive" if printed_total > 0 else "zero"),
            reporting_period=period,
            currency="USD",
            page_index=0,
            row_index=line_count,
            col_index=1,
            is_total_row=True,
            is_deliberate_discrepancy=deliberate_oob,
        )
    )

    return IndependentDocumentSpec(
        doc_id=doc_id,
        split=split,
        category=category,
        difficulty=difficulty,
        generator_engine=gen_engine,
        font_role=font_role,
        seed=seed,
        reporting_period=period,
        currency="USD",
        title=f"{category.replace('_', ' ').upper()} — {period} ({doc_id})",
        has_deliberate_discrepancy=deliberate_oob,
        discrepancy_delta=oob_delta,
        expected_amounts=expected,
    )


def _load_independent_ttf(role: str, px: int) -> ImageFont.FreeTypeFont:
    fname = FONT_FILES.get(role, "LiberationSans-Regular.ttf")
    fp = BUNDLED_FONT_DIR / fname
    if not fp.is_file():
        fp = Path("/usr/share/fonts/truetype/liberation") / fname
    if not fp.is_file():
        raise FileNotFoundError(f"Required independent font asset missing: {fname}")
    return ImageFont.truetype(str(fp), size=px)


def render_independent_document(spec: IndependentDocumentSpec, out_pdf: Path) -> dict[str, Any]:
    """Render PDF from an IndependentDocumentSpec using one of 3 distinct generator engines."""
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(spec.seed)

    if spec.generator_engine == "reportlab":
        c = rl_canvas.Canvas(str(out_pdf), pagesize=letter, invariant=1)
        font_name = "Courier" if spec.font_role == "monospace" else ("Times-Roman" if spec.font_role == "serif" else "Helvetica")
        bold_name = "Courier-Bold" if spec.font_role == "monospace" else ("Times-Bold" if spec.font_role == "serif" else "Helvetica-Bold")
        c.setFont(bold_name, 11)
        c.drawString(54, 754, spec.title)
        c.setFont(bold_name, 9.5)
        c.drawString(54, 728, "Account / Description")
        c.drawRightString(540, 728, spec.reporting_period)
        c.line(52, 722, 545, 722)
        y = 706
        for item in spec.expected_amounts:
            if item.is_total_row:
                c.line(52, y + 11, 545, y + 11)
                c.setFont(bold_name, 9.5)
            else:
                c.setFont(font_name, 9.5)
            c.drawString(54, y, item.label)
            c.drawRightString(540, y, item.raw_rendered)
            y -= 17
        c.line(52, y + 12, 545, y + 12)
        c.showPage()
        c.save()
    elif spec.generator_engine == "fpdf2":
        pdf = FPDF(format="Letter")
        pdf.set_auto_page_break(False)
        pdf.add_page()
        fam = "Courier" if spec.font_role == "monospace" else ("Times" if spec.font_role == "serif" else "Helvetica")
        pdf.set_font(fam, "B", 11)
        pdf.cell(0, 8, spec.title.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(fam, "B", 9)
        pdf.cell(125, 6, "Account / Description", border="B")
        pdf.cell(60, 6, spec.reporting_period, border="B", align="R", new_x="LMARGIN", new_y="NEXT")
        for item in spec.expected_amounts:
            pdf.set_font(fam, "B" if item.is_total_row else "", 9)
            bdr = "TB" if item.is_total_row else ""
            pdf.cell(125, 6, item.label, border=bdr)
            pdf.cell(60, 6, item.raw_rendered, border=bdr, align="R", new_x="LMARGIN", new_y="NEXT")
        pdf.output(str(out_pdf))
    else:
        # Pillow deterministic scanned image -> PDF using verified Liberation TTFs
        dpi = 200
        w_px, h_px = int(8.5 * dpi), int(11.0 * dpi)
        img = Image.new("RGB", (w_px, h_px), (253, 253, 253))
        dr = ImageDraw.Draw(img)
        f_head = _load_independent_ttf("proportional_bold", 34)
        f_body = _load_independent_ttf(spec.font_role, 28)
        dr.text((130, 120), spec.title, fill=(14, 14, 14), font=f_head)
        y = 220
        step = max(56, int((h_px - 320) / max(1, len(spec.expected_amounts))))
        for item in spec.expected_amounts:
            dr.text((130, y), item.label, fill=(16, 16, 16), font=f_body)
            bb = f_body.getbbox(item.raw_rendered)
            aw = bb[2] - bb[0]
            dr.text((1520 - aw, y), item.raw_rendered, fill=(14, 14, 14), font=f_body)
            y += step
        if spec.difficulty == "moderately_degraded":
            img = img.rotate(rng.uniform(-1.3, 1.3), expand=False, fillcolor=(248, 248, 248))
            img = img.filter(ImageFilter.GaussianBlur(radius=0.5))
        elif spec.difficulty == "difficult_scanned":
            img = img.rotate(rng.uniform(-2.0, 2.0), expand=False, fillcolor=(240, 240, 238))
            img = img.filter(ImageFilter.GaussianBlur(radius=0.8))
        buf = BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        c = rl_canvas.Canvas(str(out_pdf), pagesize=(612, 792), invariant=1)
        c.drawImage(ImageReader(buf), 0, 0, width=612, height=792)
        c.showPage()
        c.save()

    return {
        "docId": spec.doc_id,
        "pdfSha256": hashlib.sha256(out_pdf.read_bytes()).hexdigest(),
        "generatorEngine": spec.generator_engine,
        "expectedValues": len(spec.expected_amounts),
    }
