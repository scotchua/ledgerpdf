"""Deterministic seeded corpus generator for LedgerPDF Native Editor Validation Lab (Phase 11).

Generates synthetic PDFs ONLY (no client data, no network calls) outside the Git repository under
/tmp/ledgerpdf-gemini-validation-artifacts/ using 4 independent PDF generators:
  1. ReportLab
  2. pikepdf direct content streams
  3. pypdf + Pillow raster/hybrid builders
  4. Apple Quartz / CoreGraphics (macOS CGPDFContextCreateWithURL; deterministic fallback elsewhere)

Main corpus: 3,500 distinct PDFs across the 8 required categories.
Held-out corpus: 200 distinct PDFs generated from an independent seed and frozen with SHA-256 checksums
before validation begins.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import random
import shutil
import sys
from typing import Any

# Ensure engine package is importable when run directly
REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import pikepdf  # noqa: E402
from pikepdf import Array, Dictionary, Name, Stream  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
import pypdf  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.pdfgen.canvas import Canvas  # noqa: E402

from workpaper_engine import session_store  # noqa: E402
from workpaper_engine.geometry import visual_to_user  # noqa: E402
from workpaper_engine.native_editor.content_parser import resolve_page_geometry  # noqa: E402

try:
    import Quartz  # type: ignore
    from CoreFoundation import CFURLCreateFromFileSystemRepresentation, kCFAllocatorDefault  # type: ignore

    HAVE_QUARTZ = True
except Exception:
    HAVE_QUARTZ = False


DEFAULT_ARTIFACTS_ROOT = Path("/tmp/ledgerpdf-gemini-validation-artifacts")

MAIN_COUNTS: dict[str, int] = {
    "native_text": 1000,
    "subset_fonts": 500,
    "multi_column": 500,
    "accounting": 500,
    "rotated_cropped": 250,
    "tagged": 250,
    "shared_objects": 250,
    "mixed_content": 250,
}

HELDOUT_COUNTS: dict[str, int] = {
    "native_text": 40,
    "subset_fonts": 25,
    "multi_column": 25,
    "accounting": 30,
    "rotated_cropped": 20,
    "tagged": 20,
    "shared_objects": 20,
    "mixed_content": 20,
}

_FONT_REG_DONE = False


def _ensure_reportlab_fonts() -> dict[str, Path]:
    std = REPO_ROOT / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts"
    fonts = {
        "LibSansReg": std / "LiberationSans-Regular.ttf",
        "LibSansBold": std / "LiberationSans-Bold.ttf",
        "LibSansItalic": std / "LiberationSans-Italic.ttf",
    }
    global _FONT_REG_DONE
    if not _FONT_REG_DONE:
        for name, p in fonts.items():
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(p)))
        _FONT_REG_DONE = True
    return fonts


def _unique_memo_lines(rng: random.Random, doc_id: str) -> tuple[list[str], str]:
    topics = ["revenue accrual", "lease schedule", "inventory reserve", "deferred tax", "fixed asset", "intercompany"]
    actions = ["verified against supporting ledger", "reconciled with bank confirmation", "reviewed for cutoff compliance", "validated by engagement partner"]
    t = rng.choice(topics)
    a = rng.choice(actions)
    code = f"REF-{rng.randint(1000, 9999)}-{doc_id}"
    lines = [
        f"Audit memo {code}: {t} testing was",
        f"{a} cleanly during interim work.",
        "No unresolved discrepancies remain open.",
    ]
    replacement = f"Audit memo {code}: {t} confirmed clean and finalized."
    return lines, replacement


def _build_quartz_pdf(lines: list[str], out_path: Path, *, page_w: float = 612.0, page_h: float = 792.0, rotation: int = 0) -> bool:
    if not HAVE_QUARTZ:
        return False
    out_bytes = str(out_path).encode("utf-8")
    url = CFURLCreateFromFileSystemRepresentation(kCFAllocatorDefault, out_bytes, len(out_bytes), False)
    rect = Quartz.CGRectMake(0, 0, page_w, page_h)
    ctx = Quartz.CGPDFContextCreateWithURL(url, rect, None)
    if ctx is None:
        return False
    try:
        Quartz.CGPDFContextBeginPage(ctx, None)
        Quartz.CGContextSelectFont(ctx, b"Helvetica", 11.0, Quartz.kCGEncodingMacRoman)
        for idx, line_txt in enumerate(lines):
            b_txt = line_txt.encode("mac_roman", "replace")
            Quartz.CGContextShowTextAtPoint(ctx, 72.0, page_h - 80.0 - idx * 16.0, b_txt, len(b_txt))
        Quartz.CGPDFContextEndPage(ctx)
    finally:
        Quartz.CGPDFContextClose(ctx)
    if rotation:
        raw = out_path.read_bytes()
        with pikepdf.open(BytesIO(raw)) as pdf:
            pdf.pages[0].Rotate = rotation
            pdf.save(out_path)
    return True


def _esc_pdf_literal(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pikepdf_text_pdf(lines: list[str], out_path: Path, *, page_size: tuple[float, float] = (612.0, 792.0), align: str = "left", extra_ops: str = "", font_name: str = "/Helvetica") -> None:
    w, h = page_size
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(w, h))
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name(font_name)))
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    y = h - 84.0
    ops = ["BT /F1 11 Tf"]
    for idx, line_txt in enumerate(lines):
        w_est = len(line_txt) * 5.5
        if align == "center":
            x = max(72.0, (w - w_est) / 2.0)
        elif align == "right":
            x = max(72.0, w - 72.0 - w_est)
        else:
            x = 72.0
        ops.append(f"1 0 0 1 {x:.2f} {y - idx * 15.0:.2f} Tm ({_esc_pdf_literal(line_txt)}) Tj")
    ops.append("ET")
    if extra_ops:
        ops.append(extra_ops)
    page.Contents = pdf.make_stream("\n".join(ops).encode("latin-1", "replace"))
    pdf.save(out_path)


def _generate_one(task: tuple[str, str, int, int, str]) -> dict[str, Any]:
    split_name, category, idx, seed, out_file_str = task
    out_path = Path(out_file_str)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    doc_id = f"{split_name}_{category}_{idx:04d}"
    _ensure_reportlab_fonts()

    lines, replacement = _unique_memo_lines(rng, doc_id)
    page_sizes = [(612.0, 792.0), (595.28, 841.89), (612.0, 1008.0)]
    pw, ph = page_sizes[idx % len(page_sizes)]
    generator = "pikepdf"
    expected_behavior = "valid"
    extra_meta: dict[str, Any] = {"replacement": replacement}

    if category == "native_text":
        gen_choice = idx % 4
        align = ["left", "center", "right", "justify"][idx % 4]
        if gen_choice == 0:
            generator = "reportlab"
            c = Canvas(str(out_path), pagesize=(pw, ph), invariant=1)
            c.setFont("Helvetica", 11)
            for li, line_txt in enumerate(lines):
                x = 72.0 if align in ("left", "justify") else ((pw / 2.0) if align == "center" else (pw - 72.0))
                if align == "center":
                    c.drawCentredString(x, ph - 84.0 - li * 15.0, line_txt)
                elif align == "right":
                    c.drawRightString(x, ph - 84.0 - li * 15.0, line_txt)
                else:
                    c.drawString(x, ph - 84.0 - li * 15.0, line_txt)
            c.save()
        elif gen_choice == 1:
            generator = "pikepdf"
            _make_pikepdf_text_pdf(lines, out_path, page_size=(pw, ph), align=align)
        elif gen_choice == 2:
            generator = "pypdf+pikepdf"
            tmp = BytesIO()
            c = Canvas(tmp, pagesize=(pw, ph), invariant=1)
            c.setFont("Times-Roman", 11)
            for li, line_txt in enumerate(lines):
                c.drawString(72.0, ph - 84.0 - li * 15.5, line_txt)
            c.save()
            reader = pypdf.PdfReader(BytesIO(tmp.getvalue()))
            writer = pypdf.PdfWriter()
            writer.add_page(reader.pages[0])
            with open(out_path, "wb") as f:
                writer.write(f)
        else:
            if HAVE_QUARTZ and _build_quartz_pdf(lines, out_path, page_w=pw, page_h=ph):
                generator = "apple_quartz"
            else:
                generator = "pikepdf"
                _make_pikepdf_text_pdf(lines, out_path, page_size=(pw, ph), align="left", font_name="/Courier")
        extra_meta["alignment"] = align

    elif category == "subset_fonts":
        generator = "reportlab_ttf_subset"
        font_choice = ["LibSansReg", "LibSansBold", "LibSansItalic"][idx % 3]
        c = Canvas(str(out_path), pagesize=(612, 792), invariant=1)
        c.setFont(font_choice, 12)
        base_str = f"Schedule note {doc_id}: Cash balance 123.45 verified."
        c.drawString(72, 700, base_str)
        c.drawString(72, 682, f"Secondary line ref {rng.randint(100, 999)}.")
        c.save()
        extra_meta["fontChoice"] = font_choice
        # Extension target includes characters absent from subset ('Q','W','Z','€','é') + unsupported emoji for refusal test
        extra_meta["extensibleText"] = f"Updated QWZX €1,250.00 résumé ({doc_id[-4:]})"
        extra_meta["missingGlyphText"] = f"Unsupported snowman \u2603 {doc_id[-4:]}"

    elif category == "multi_column":
        cols = 2 if idx % 3 != 0 else 3
        generator = "reportlab" if idx % 2 == 0 else "pikepdf"
        left_lines = [
            f"Left col {idx:04d}: Primary",
            "quarterly revenue item",
            "and balance totals.",
        ]
        right_lines = [
            f"Right col {doc_id}",
            "must stay untouched",
            "during left reflow.",
        ]
        if generator == "reportlab":
            c = Canvas(str(out_path), pagesize=(612, 792), invariant=1)
            c.setFont("Helvetica", 10.5)
            for li, txt in enumerate(left_lines):
                c.drawString(48, 710 - li * 14, txt)
            col2_x = 230 if cols == 3 else 325
            for li, txt in enumerate(right_lines):
                c.drawString(col2_x, 710 - li * 14, txt)
            if cols == 3:
                c.drawString(430, 710, f"Col3 {idx}: $4,321.00")
            c.save()
        else:
            col2_x = 230 if cols == 3 else 325
            pdf = pikepdf.Pdf.new()
            page = pdf.add_blank_page(page_size=(612, 792))
            font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
            page.Resources = Dictionary(Font=Dictionary(F1=font))
            s = ["BT /F1 10.5 Tf"]
            for li, txt in enumerate(left_lines):
                s.append(f"1 0 0 1 48 {710 - li * 14} Tm ({_esc_pdf_literal(txt)}) Tj")
            for li, txt in enumerate(right_lines):
                s.append(f"1 0 0 1 {col2_x} {710 - li * 14} Tm ({_esc_pdf_literal(txt)}) Tj")
            if cols == 3:
                s.append(f"1 0 0 1 430 710 Tm (Col3 {idx}: $4,321.00) Tj")
            s.append("ET")
            page.Contents = pdf.make_stream("\n".join(s).encode("latin-1"))
            pdf.save(out_path)
        extra_meta["columns"] = cols
        extra_meta["rightAnchor"] = f"Right col {doc_id}"

    elif category == "accounting":
        generator = "pikepdf+workpaper_v14"
        amt_a = "8,175.00"
        var_num = 250 + (idx % 5) * 10
        stated = f"{15100 + var_num:,}.00"
        pdf = pikepdf.Pdf.new()
        font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
        p0 = pdf.add_blank_page(page_size=(612, 792))
        p0.Resources = Dictionary(Font=Dictionary(F1=font))
        p0_ops = (
            f"BT /F1 11 Tf\n"
            f"1 0 0 1 48 720 Tm (Workpaper {doc_id}: Review) Tj\n"
            f"1 0 0 1 48 705 Tm (note beside cash schedule.) Tj\n"
            f"1 0 0 1 260 740 Tm (Account) Tj\n"
            f"1 0 0 1 415 740 Tm (2025) Tj\n"
            f"1 0 0 1 505 740 Tm (2024) Tj\n"
            f"1 0 0 1 260 710 Tm (Cash Operating) Tj\n"
            f"1 0 0 1 415 710 Tm ({amt_a}) Tj\n"
            f"1 0 0 1 505 710 Tm (7,400.00) Tj\n"
            f"1 0 0 1 260 690 Tm (Cash Operating) Tj\n"
            f"1 0 0 1 415 690 Tm ({amt_a}) Tj\n"
            f"1 0 0 1 505 690 Tm (6,100.00) Tj\n"
            f"1 0 0 1 260 670 Tm (Rebate) Tj\n"
            f"1 0 0 1 407 670 Tm (\\() Tj\n"
            f"1 0 0 1 417 670 Tm (1,250.00) Tj\n"
            f"1 0 0 1 466 670 Tm (\\)) Tj\n"
            f"1 0 0 1 505 670 Tm (900.00) Tj\n"
            f"1 0 0 1 260 645 Tm (Stated Total) Tj\n"
            f"1 0 0 1 415 645 Tm ({stated}) Tj\n"
            f"ET\n"
        )
        p0.Contents = pdf.make_stream(p0_ops.encode("latin-1"))
        p1 = pdf.add_blank_page(page_size=(612, 792))
        p1.Resources = Dictionary(Font=Dictionary(F1=font))
        p1.Contents = pdf.make_stream(f"BT /F1 11 Tf 1 0 0 1 72 720 Tm (Memo {doc_id}: schedule reconciled.) Tj ET\n".encode("latin-1"))
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem(f"Sched {idx}", 0))
            ol.root.append(pikepdf.OutlineItem(f"Memo {idx}", 1))
        # Normalized visual rects matching exact coordinates above (page height 792, baseline top = (792-y)/792)
        def nbox(x0: float, y_bl: float, bw: float) -> list[float]:
            t = (792.0 - (y_bl + 10.0)) / 792.0
            b = (792.0 - (y_bl - 2.0)) / 792.0
            return [round(x0 / 612.0, 4), round(t, 4), round((x0 + bw) / 612.0, 4), round(b, 4)]

        fp0 = sha256(f"src:{doc_id}".encode()).hexdigest()
        total_cents = 817500 + 817500 - 125000
        stated_cents = total_cents + var_num * 100
        session = {
            "formatVersion": 14,
            "sources": [{"id": "src_0", "name": "trial_balance.pdf", "sha256": fp0, "pageCount": 1}],
            "pages": [
                {"id": "pg0", "label": "A-1", "status": "reviewed", "sourceId": "src_0", "sourceIndex": 0},
                {"id": "pg1", "label": "A-2", "status": "prepared"},
            ],
            "marks": [{"id": "mk_1", "page": "pg0", "kind": "tick", "nx": 0.78, "ny": 0.11, "author": "CP"}],
            "connectors": [{"id": "cn_1", "a": {"page": "pg0", "nx": 0.85, "ny": 0.14}, "b": {"page": "pg1", "nx": 0.2, "ny": 0.1}}],
            "tapes": [
                {
                    "id": "tp_cash",
                    "page": "pg0",
                    "title": "Cash Footing",
                    "entries": [
                        {"op": "+", "amount": amt_a, "cents": 817500, "source": {"page": "pg0", "fingerprint": fp0, "sourceIndex": 0, "rect": nbox(415, 710, 46), "text": amt_a}},
                        {"op": "+", "amount": amt_a, "cents": 817500, "source": {"page": "pg0", "fingerprint": fp0, "sourceIndex": 0, "rect": nbox(415, 690, 46), "text": amt_a}},
                        {"op": "+", "amount": "-1,250.00", "cents": -125000, "source": {"page": "pg0", "fingerprint": fp0, "sourceIndex": 0, "rect": nbox(407, 670, 62), "text": "(1,250.00)"}},
                    ],
                    "totalCents": total_cents,
                    "footing": {
                        "expectedCents": stated_cents,
                        "statedSource": {"page": "pg0", "fingerprint": fp0, "sourceIndex": 0, "rect": nbox(415, 645, 52), "text": stated},
                    },
                }
            ],
            "footingExceptions": [
                {
                    "id": f"ex-{idx}",
                    "page": "pg0",
                    "tapeId": "tp_cash",
                    "detail": f"DOES NOT FOOT. Difference {var_num}.00.",
                    "actor": "human",
                    "author": "CP",
                    "created": "2026-12-10T00:00:00Z",
                    "followUps": [],
                },
                {
                    "id": f"ex-waived-{idx}",
                    "page": "pg0",
                    "detail": "Prior year rounding immaterial",
                    "actor": "human",
                    "author": "CP",
                    "created": "2026-12-10T00:05:00Z",
                    "followUps": [],
                    "disposition": {"decision": "waived", "reason": f"Human waiver #{idx}: immaterial rounding", "by": "CP", "at": "2026-12-10T01:00:00Z", "actor": "human"},
                },
            ],
        }
        session_store.embed_session(pdf, session)
        pdf.save(out_path)
        pdf.close()
        extra_meta["varianceCents"] = var_num * 100
        extra_meta["stated"] = stated

    elif category == "rotated_cropped":
        rot = [90, 180, 270, 0][idx % 4]
        crop_dx = 18.0 + (idx % 5) * 6.0
        crop_dy = 24.0 + (idx % 4) * 5.0
        inherited = (idx % 3 == 0) and rot != 0
        if idx % 4 == 3 and HAVE_QUARTZ and _build_quartz_pdf(lines, out_path, page_w=612.0, page_h=792.0, rotation=0):
            generator = "apple_quartz+pikepdf"
            with pikepdf.open(out_path, allow_overwriting_input=True) as pdf:
                pdf.pages[0].CropBox = [crop_dx, crop_dy, 612.0 - crop_dx, 792.0 - crop_dy]
                pdf.save(out_path)
        else:
            generator = "pikepdf_inherited_rot" if inherited else "pikepdf_page_rot"
            pdf = pikepdf.Pdf.new()
            page = pdf.add_blank_page(page_size=(612, 792))
            font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
            page.Resources = Dictionary(Font=Dictionary(F1=font))
            page.CropBox = [crop_dx, crop_dy, 612.0 - crop_dx, 792.0 - crop_dy]
            if rot and not inherited:
                page.Rotate = rot
            if inherited:
                pdf.Root.Pages[Name("/Rotate")] = rot
            pg, _mbox, _uu = resolve_page_geometry(pdf.pages[0].obj)
            dw, dh = pg.display_size
            basis = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}[rot]
            ops_s = ["BT /F1 11 Tf"]
            for li, txt in enumerate(lines[:2]):
                ux, uy = visual_to_user(pg, 72.0 / dw, (80.0 + li * 16.0) / dh)
                ops_s.append(f"{basis[0]} {basis[1]} {basis[2]} {basis[3]} {ux:.2f} {uy:.2f} Tm ({_esc_pdf_literal(txt)}) Tj")
            ops_s.append("ET")
            page.Contents = pdf.make_stream("\n".join(ops_s).encode("latin-1"))
            pdf.save(out_path)
        extra_meta["rotation"] = rot
        extra_meta["inherited"] = inherited

    elif category == "tagged":
        malformed = (idx % 8 == 7)  # ~12.5% malformed structure trees for refusal verification
        generator = "pikepdf_malformed_tag" if malformed else "pikepdf_tagged"
        expected_behavior = "refuse_unsafe_tag" if malformed else "valid"
        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612, 792))
        font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
        page.Resources = Dictionary(Font=Dictionary(F1=font))
        page.StructParents = 0
        page.Contents = pdf.make_stream(
            (
                f"/H1 << /MCID 0 >> BDC\n"
                f"BT /F1 14 Tf 1 0 0 1 72 720 Tm (Heading {doc_id}) Tj ET\nEMC\n"
                f"/P << /MCID 1 >> BDC\n"
                f"BT /F1 11 Tf 1 0 0 1 72 690 Tm ({_esc_pdf_literal(lines[0])}) Tj\n"
                f"1 0 0 1 72 675 Tm ({_esc_pdf_literal(lines[1])}) Tj ET\nEMC\n"
                f"/P << /MCID 2 >> BDC\n"
                f"BT /F1 11 Tf 1 0 0 1 72 580 Tm (Footer summary item {idx}.) Tj ET\nEMC\n"
            ).encode("latin-1")
        )
        st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
        doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
        if malformed:
            # Deliberately drop MCID 1 from ParentTree & kids -> structure tree is broken
            p0 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=page.obj, K=0))
            doc_elem[Name("/K")] = Array([p0])
            pt = pdf.make_indirect(Dictionary(Nums=Array([0, Array([p0])])))
        else:
            e0 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=page.obj, K=0))
            e1 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=1))
            e2 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=2))
            doc_elem[Name("/K")] = Array([e0, e1, e2])
            pt = pdf.make_indirect(Dictionary(Nums=Array([0, Array([e0, e1, e2])])))
        st_root[Name("/K")] = Array([doc_elem])
        st_root[Name("/ParentTree")] = pt
        pdf.Root.StructTreeRoot = st_root
        pdf.Root.MarkInfo = Dictionary(Marked=True)
        pdf.save(out_path)
        extra_meta["malformed"] = malformed

    elif category == "shared_objects":
        generator = "pikepdf+pillow_xobject"
        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612, 792))
        font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
        # Unique RGB image per doc so SHA-256 is unique
        c_r, c_g, c_b = (40 + (idx * 7) % 180), (60 + (idx * 13) % 160), (90 + (idx * 17) % 140)
        im = Image.new("RGB", (32, 32), (c_r, c_g, c_b))
        d = ImageDraw.Draw(im)
        d.line((0, 0, 31, 31), fill=(255, 255, 255), width=2)
        im_stream = Stream(pdf, im.tobytes())
        im_stream[Name("/Type")] = Name("/XObject")
        im_stream[Name("/Subtype")] = Name("/Image")
        im_stream[Name("/Width")] = 32
        im_stream[Name("/Height")] = 32
        im_stream[Name("/ColorSpace")] = Name("/DeviceRGB")
        im_stream[Name("/BitsPerComponent")] = 8
        im_ref = pdf.make_indirect(im_stream)
        page.Resources = Dictionary(Font=Dictionary(F1=font), XObject=Dictionary(ImShared=im_ref))
        # Draw ImShared twice (two isolated placements) plus reference label
        page.Contents = pdf.make_stream(
            (
                f"BT /F1 11 Tf 1 0 0 1 72 740 Tm (Shared image fixture {doc_id}) Tj ET\n"
                f"q 64 0 0 64 72 600 cm /ImShared Do Q\n"
                f"q 64 0 0 64 360 600 cm /ImShared Do Q\n"
            ).encode("latin-1")
        )
        pdf.save(out_path)
        extra_meta["rgb"] = [c_r, c_g, c_b]

    elif category == "mixed_content":
        generator = "reportlab+pikepdf_links" if idx % 2 == 0 else "pikepdf_mixed"
        c = Canvas(str(out_path), pagesize=(612, 792), invariant=1)
        c.setFont("Helvetica", 11)
        for li, line_txt in enumerate(lines):
            c.drawString(72, 710 - li * 15, line_txt)
        c.setStrokeColorRGB(0.2, 0.4, 0.7)
        c.rect(72, 540, 140, 50, stroke=1, fill=0)
        c.drawString(82, 560, f"Schedule Box #{idx}")
        c.linkURL("https://example.invalid/workpaper", (72, 540, 212, 590), relative=0)
        c.save()

    rel_posix = out_path.name
    for anchor in (f"{split_name}_corpus/",):
        posix_all = out_path.as_posix()
        if anchor in posix_all:
            rel_posix = anchor + posix_all.split(anchor, 1)[1]
            break

    digest = sha256(out_path.read_bytes()).hexdigest()
    return {
        "docId": doc_id,
        "split": split_name,
        "category": category,
        "generator": generator,
        "expectedBehavior": expected_behavior,
        "sha256": digest,
        "relPath": rel_posix,
        "path": rel_posix,
        "meta": extra_meta,
    }


def _build_split(artifacts_root: Path, split_name: str, counts: dict[str, int], base_seed: int, workers: int) -> list[dict[str, Any]]:
    tasks: list[tuple[str, str, int, int, str]] = []
    seed_cursor = base_seed
    for cat, count in counts.items():
        for i in range(count):
            seed_cursor += 1
            out_file = artifacts_root / f"{split_name}_corpus" / cat / f"{cat}_{i:04d}.pdf"
            tasks.append((split_name, cat, i, seed_cursor, str(out_file)))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        records = list(pool.map(_generate_one, tasks, chunksize=25))
    shas = [r["sha256"] for r in records]
    assert len(shas) == len(set(shas)), f"Duplicate SHA detected in {split_name}!"
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate LedgerPDF Phase 11 synthetic validation corpora.")
    parser.add_argument("--artifacts-root", type=Path, default=DEFAULT_ARTIFACTS_ROOT)
    parser.add_argument("--workers", type=int, default=min(14, max(2, os.cpu_count() or 4)))
    parser.add_argument("--clean", action="store_true", help="Remove existing corpus directory before generating.")
    args = parser.parse_args()

    root: Path = args.artifacts_root
    if args.clean and root.exists():
        shutil.rmtree(root)
    (root / "manifests").mkdir(parents=True, exist_ok=True)

    main_records = _build_split(root, "main", MAIN_COUNTS, base_seed=20261217, workers=args.workers)
    heldout_records = _build_split(root, "heldout", HELDOUT_COUNTS, base_seed=99000100, workers=args.workers)

    all_shas = {r["sha256"] for r in main_records} | {r["sha256"] for r in heldout_records}
    assert len(all_shas) == len(main_records) + len(heldout_records), "Cross-split SHA collision!"

    main_manifest = {
        "manifestVersion": 2,
        "portable": True,
        "split": "main",
        "platform": platform.platform(),
        "quartzAvailable": HAVE_QUARTZ,
        "totalDocs": len(main_records),
        "countsByCategory": MAIN_COUNTS,
        "records": main_records,
    }
    heldout_manifest = {
        "manifestVersion": 2,
        "portable": True,
        "split": "heldout_frozen",
        "platform": platform.platform(),
        "quartzAvailable": HAVE_QUARTZ,
        "totalDocs": len(heldout_records),
        "countsByCategory": HELDOUT_COUNTS,
        "records": heldout_records,
    }
    (root / "manifests" / "main_manifest.json").write_text(json.dumps(main_manifest, indent=2), encoding="utf-8")
    (root / "manifests" / "heldout_manifest.json").write_text(json.dumps(heldout_manifest, indent=2), encoding="utf-8")
    print(
        f"Generated main={len(main_records)} unique PDFs, heldout={len(heldout_records)} unique PDFs "
        f"(total={len(all_shas)}) under {root} (Quartz={HAVE_QUARTZ})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
