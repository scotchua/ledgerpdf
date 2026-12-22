#!/usr/bin/env python3
"""Deterministic synthetic validation corpus generator (M136-M138).

Generates OUTSIDE Git:
- 2,000 distinct synthetic PDFs across 10 standard document families (200 each).
- 500 difficult/unusual synthetic PDFs across 10 edge families (50 each).
- Frozen expected-output manifest derived strictly from generator specifications
  (NEVER from the production engine being tested).

Zero client data. 100% synthetic, deterministic per-document SHA-256 unique PDFs.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random
import sys
import time
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Permissions, String
from PIL import Image, ImageDraw

STANDARD_FAMILIES = (
    "native_financial",
    "mixed_sizes",
    "image_scans",
    "duplicate_images",
    "duplicate_fonts",
    "tagged_reports",
    "untagged_tables",
    "audit_binders",
    "rotated_cropped",
    "unicode_long_names",
)

DIFFICULT_FAMILIES = (
    "corrupt_truncated",
    "encrypted_pdf",
    "signed_pdf",
    "faint_accounting_marks",
    "skewed_scans",
    "blank_and_near_blank",
    "broken_bookmarks",
    "mixed_native_and_scan",
    "margin_collision",
    "extreme_boxes",
)


def _pdf_escape(text: str) -> bytes:
    cleaned = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return cleaned.encode("latin-1", errors="replace")


def _make_text_stream(lines: list[tuple[float, float, int, str]]) -> bytes:
    parts = [b"BT"]
    for x, y, size, txt in lines:
        parts.append(f"/F1 {size} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm (".encode("ascii") + _pdf_escape(txt) + b") Tj")
    parts.append(b"ET\n")
    return b"\n".join(parts)


def _add_helvetica(pdf: pikepdf.Pdf) -> Dictionary:
    return pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))


def _add_image_xobject(pdf: pikepdf.Pdf, img: Image.Image) -> pikepdf.Stream:
    buf = BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=78)
    s = pdf.make_stream(buf.getvalue())
    s[Name("/Type")] = Name("/XObject")
    s[Name("/Subtype")] = Name("/Image")
    s[Name("/Width")] = img.width
    s[Name("/Height")] = img.height
    s[Name("/ColorSpace")] = Name("/DeviceRGB")
    s[Name("/BitsPerComponent")] = 8
    s[Name("/Filter")] = Name("/DCTDecode")
    return s


def _make_scan_image(rng: random.Random, *, label: str, tilt_deg: float = 0.0, faint: bool = False) -> Image.Image:
    w, h = 240, 310
    bg = (242 + rng.randint(-6, 6), 240 + rng.randint(-6, 6), 234 + rng.randint(-6, 6))
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    ink = (155, 155, 155) if faint else (25, 25, 25)
    d.rectangle((6, 6, w - 7, h - 7), outline=(40, 40, 40), width=2)
    d.text((22, 32), label[:28], fill=ink)
    d.text((22, 58), "$8,175.00  (1,234.56)", fill=ink)
    d.text((22, 82), "450.00-   890.25 CR", fill=ink)
    # tiny decimal & checkmark
    d.rectangle((22, 118, 23, 119), fill=ink)
    d.line((40, 120, 46, 126, 58, 112), fill=ink, width=2)
    if tilt_deg != 0.0:
        img = img.rotate(tilt_deg, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    return img


def _save_pdf(pdf: pikepdf.Pdf, path: Path, **save_kwargs: Any) -> str:
    use_det = "encryption" not in save_kwargs
    pdf.save(path, deterministic_id=use_det, **save_kwargs)
    return sha256(path.read_bytes()).hexdigest()


def _build_standard(family: str, idx: int, out_dir: Path, rng: random.Random) -> dict[str, Any]:
    amt = f"{rng.randint(100, 99999):,}.{rng.randint(0, 99):02d}"
    fname = f"{family}_{idx:04d}.pdf"
    if family == "unicode_long_names":
        fname = f"unicode_cafe_resume_financial_statement_working_binder_section_{idx:04d}.pdf"
    out_path = out_dir / fname

    pdf = pikepdf.new()
    font = _add_helvetica(pdf)
    pdf.docinfo["/Title"] = f"Synthetic {family} #{idx:04d} (${amt})"
    expected_pages = 1
    expected_tagged = False
    expected_dup_imgs = False
    expected_rotated = False

    if family == "native_financial":
        expected_pages = 2
        for pno in range(2):
            pg = pdf.add_blank_page(page_size=(612, 792))
            pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
            pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
                (54, 730, 13, f"Financial Statement {idx:04d} - Page {pno + 1}"),
                (54, 700, 10, f"Cash Balance: ${amt}   Variance: $250.00"),
                (54, 680, 10, "Loss: (1,234.56)   Trailing: 450.00-   Credit: 890.25 CR"),
            ]))
    elif family == "mixed_sizes":
        expected_pages = 3
        sizes = [(612, 792), (612, 1008), (595, 842)]
        for pno, sz in enumerate(sizes):
            pg = pdf.add_blank_page(page_size=sz)
            pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
            pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
                (48, sz[1] - 60, 11, f"Mixed Size {idx:04d} p.{pno + 1} ({sz[0]}x{sz[1]}) ${amt}")
            ]))
    elif family == "image_scans":
        expected_pages = 1
        im = _add_image_xobject(pdf, _make_scan_image(rng, label=f"Scan #{idx:04d} ${amt}"))
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im}))
        pg.obj[Name("/Contents")] = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q\n")
    elif family == "duplicate_images":
        expected_pages = 2
        expected_dup_imgs = True
        raw_img = _make_scan_image(rng, label=f"Shared Logo #{idx:04d}")
        for pno in range(2):
            im = _add_image_xobject(pdf, raw_img)
            pg = pdf.add_blank_page(page_size=(612, 792))
            pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}), XObject=Dictionary({"/Im0": im}))
            pg.obj[Name("/Contents")] = pdf.make_stream(
                b"q 180 0 0 220 54 480 cm /Im0 Do Q\n" +
                _make_text_stream([(54, 730, 11, f"DupImg Doc {idx:04d} p.{pno + 1} ${amt}")])
            )
    elif family == "duplicate_fonts":
        expected_pages = 2
        for pno in range(2):
            f_dup = _add_helvetica(pdf)
            pg = pdf.add_blank_page(page_size=(612, 792))
            pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": f_dup}))
            pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
                (54, 720, 11, f"DupFont Doc {idx:04d} p.{pno + 1} ${amt}")
            ]))
    elif family == "tagged_reports":
        expected_tagged = True
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(
            b"/H1 <</MCID 0>> BDC " + _make_text_stream([(54, 730, 14, f"Tagged Report {idx:04d}")]) + b" EMC\n"
            + b"/P <</MCID 1>> BDC " + _make_text_stream([(54, 700, 11, f"Amount ${amt}")]) + b" EMC\n"
        )
        pg.obj[Name("/StructParents")] = 0
        doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document")))
        h1 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=pg.obj, K=0))
        p_el = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=pg.obj, K=1))
        doc_elem[Name("/K")] = Array([h1, p_el])
        pt = pdf.make_indirect(Dictionary(Nums=Array([0, Array([h1, p_el])])))
        root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot"), K=Array([doc_elem]), ParentTree=pt))
        pdf.Root[Name("/StructTreeRoot")] = root
        pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        pdf.Root[Name("/Lang")] = String("en-US")
        pdf.Root[Name("/ViewerPreferences")] = Dictionary(DisplayDocTitle=True)
    elif family == "untagged_tables":
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
            (54, 730, 12, f"Schedule Table {idx:04d}"),
            (54, 700, 10, f"Row 1  Cash               ${amt}"),
            (54, 682, 10, "Row 2  Accounts Rec       $8,175.00"),
            (54, 664, 10, "Row 3  Variance           $250.00"),
        ]))
    elif family == "audit_binders":
        expected_pages = 2
        p1 = pdf.add_blank_page(page_size=(612, 792))
        p1.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        p1.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 730, 12, f"Binder {idx:04d} Cover ${amt}")]))
        p2 = pdf.add_blank_page(page_size=(612, 792))
        p2.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        p2.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 730, 12, f"Binder {idx:04d} Support $8,175.00")]))
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem(f"Section A ({idx})", 0))
            ol.root.append(pikepdf.OutlineItem(f"Support ({idx})", 1))
    elif family == "rotated_cropped":
        expected_rotated = True
        pg = pdf.add_blank_page(page_size=(612, 792))
        rot = [90, 180, 270][idx % 3]
        pg.obj[Name("/Rotate")] = rot
        pg.obj[Name("/CropBox")] = Array([18, 18, 594, 774])
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(72, 700, 11, f"Rotated {rot} deg #{idx:04d} ${amt}")]))
    else:  # unicode_long_names
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
            (54, 730, 12, f"Unicode Name Fixture {idx:04d} Amount ${amt}")
        ]))
        pdf.docinfo["/Title"] = f"Résumé & Financial Statement #{idx:04d} — €{amt}"

    digest = _save_pdf(pdf, out_path)
    pdf.close()
    return {
        "id": f"{family}_{idx:04d}",
        "bucket": "standard",
        "family": family,
        "relPath": f"standard/{family}/{fname}",
        "sha256": digest,
        "expected": {
            "validPdf": True,
            "pageCount": expected_pages,
            "tagged": expected_tagged,
            "hasDuplicateImages": expected_dup_imgs,
            "hasRotation": expected_rotated,
            "expectRefusalOnOptimize": False,
            "sampleAmountText": amt,
        },
    }


def _build_difficult(family: str, idx: int, out_dir: Path, rng: random.Random) -> dict[str, Any]:
    fname = f"{family}_{idx:04d}.pdf"
    out_path = out_dir / fname

    if family == "corrupt_truncated":
        payload = f"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /ID {idx} >>\nTRUNCATED_{rng.randint(1000,9999)}".encode("ascii")
        out_path.write_bytes(payload)
        return {
            "id": f"{family}_{idx:04d}",
            "bucket": "difficult",
            "family": family,
            "relPath": f"difficult/{family}/{fname}",
            "sha256": sha256(payload).hexdigest(),
            "expected": {"validPdf": False, "expectRefusalOnOptimize": True, "expectedRefusalCategory": "corrupt"},
        }

    pdf = pikepdf.new()
    font = _add_helvetica(pdf)
    amt = f"{rng.randint(10, 9999):,}.{rng.randint(0, 99):02d}"

    if family == "encrypted_pdf":
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 720, 11, f"Encrypted {idx:04d} ${amt}")]))
        enc = pikepdf.Encryption(owner=f"owner-{idx}", user=f"user-{idx}", R=6, allow=Permissions(extract=False))
        digest = _save_pdf(pdf, out_path, encryption=enc)
        pdf.close()
        return {
            "id": f"{family}_{idx:04d}",
            "bucket": "difficult",
            "family": family,
            "relPath": f"difficult/{family}/{fname}",
            "sha256": digest,
            "expected": {"validPdf": True, "encrypted": True, "expectRefusalOnOptimize": True, "expectedRefusalCategory": "encrypted"},
        }

    if family == "signed_pdf":
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 720, 11, f"Signed Control {idx:04d} ${amt}")]))
        sig_v = pdf.make_indirect(Dictionary(
            Type=Name("/Sig"),
            Filter=Name("/Adobe.PPKLite"),
            SubFilter=Name("/adbe.pkcs7.detached"),
            Contents=b"\x00" * 32,
            ByteRange=Array([0, 10, 20, 30]),
            Name=String(f"Synthetic Signer {idx}"),
        ))
        sig_field = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Sig"),
            T=String(f"Signature{idx}"),
            V=sig_v,
            Rect=Array([72, 100, 272, 140]),
            P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([sig_field])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([sig_field]), SigFlags=3)
        digest = _save_pdf(pdf, out_path)
        pdf.close()
        return {
            "id": f"{family}_{idx:04d}",
            "bucket": "difficult",
            "family": family,
            "relPath": f"difficult/{family}/{fname}",
            "sha256": digest,
            "expected": {"validPdf": True, "signed": True, "expectRefusalOnOptimize": True, "expectedRefusalCategory": "signed"},
        }

    if family == "faint_accounting_marks":
        im = _add_image_xobject(pdf, _make_scan_image(rng, label=f"Faint #{idx:04d}", faint=True))
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im}))
        pg.obj[Name("/Contents")] = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q\n")
        exp = {"validPdf": True, "pageCount": 1, "expectRefusalOnOptimize": False, "classification": ["scanned_image"]}
    elif family == "skewed_scans":
        tilt = (3.0 + (idx % 3)) * (1 if idx % 2 == 0 else -1)
        im = _add_image_xobject(pdf, _make_scan_image(rng, label=f"Skew {tilt:+.1f} #{idx:04d}", tilt_deg=tilt))
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im}))
        pg.obj[Name("/Contents")] = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q\n")
        exp = {"validPdf": True, "pageCount": 1, "expectRefusalOnOptimize": False, "tiltDeg": tilt}
    elif family == "blank_and_near_blank":
        p1 = pdf.add_blank_page(page_size=(612, 792))
        p1.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        p1.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 720, 11, f"Cover {idx:04d} ${amt}")]))
        pdf.add_blank_page(page_size=(612, 792))  # true blank page 2
        exp = {"validPdf": True, "pageCount": 2, "expectedBlankPages": [2], "expectRefusalOnOptimize": False}
    elif family == "broken_bookmarks":
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 720, 11, f"Broken BM {idx:04d} ${amt}")]))
        bm_item = pdf.make_indirect(Dictionary(Title=String(f"Dangling {idx}"), Dest=Array([Name("/Fit")])))
        ol = pdf.make_indirect(Dictionary(Type=Name("/Outlines"), First=bm_item, Last=bm_item, Count=1))
        bm_item[Name("/Parent")] = ol
        pdf.Root[Name("/Outlines")] = ol
        exp = {"validPdf": True, "pageCount": 1, "expectRefusalOnOptimize": False, "hasBrokenBookmark": True}
    elif family == "mixed_native_and_scan":
        p1 = pdf.add_blank_page(page_size=(612, 792))
        p1.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        p1.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(54, 720, 11, f"Native p1 {idx:04d} ${amt}")]))
        im = _add_image_xobject(pdf, _make_scan_image(rng, label=f"Scan p2 #{idx:04d}"))
        p2 = pdf.add_blank_page(page_size=(612, 792))
        p2.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im}))
        p2.obj[Name("/Contents")] = pdf.make_stream(b"q 612 0 0 792 0 0 cm /Im0 Do Q\n")
        exp = {"validPdf": True, "pageCount": 2, "expectRefusalOnOptimize": False, "classification": ["native_text", "scanned_image"]}
    elif family == "margin_collision":
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([
            (36, 766, 10, f"TOP_HEADER_COLLISION_TEXT_{idx:04d}"),
            (36, 28, 10, f"BOTTOM_FOOTER_COLLISION_${amt}"),
        ]))
        exp = {"validPdf": True, "pageCount": 1, "expectRefusalOnOptimize": False, "expectMarginCollision": True}
    else:  # extreme_boxes
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/MediaBox")] = Array([0, 0, 612, 792])
        pg.obj[Name("/CropBox")] = Array([36, 36, 576, 756])
        pg.obj[Name("/TrimBox")] = Array([48, 48, 564, 744])
        pg.obj[Name("/BleedBox")] = Array([36, 36, 576, 756])
        pg.obj[Name("/ArtBox")] = Array([54, 54, 558, 738])
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        pg.obj[Name("/Contents")] = pdf.make_stream(_make_text_stream([(72, 700, 10, f"Extreme Boxes {idx:04d} ${amt}")]))
        exp = {"validPdf": True, "pageCount": 1, "expectRefusalOnOptimize": False, "hasExtremeBoxes": True}

    digest = _save_pdf(pdf, out_path)
    pdf.close()
    return {
        "id": f"{family}_{idx:04d}",
        "bucket": "difficult",
        "family": family,
        "relPath": f"difficult/{family}/{fname}",
        "sha256": digest,
        "expected": exp,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True, help="Corpus directory outside Git")
    parser.add_argument("--manifest-out", required=True, help="Frozen expected manifest JSON path")
    parser.add_argument("--seed", type=int, default=20261222)
    args = parser.parse_args()

    t0 = time.perf_counter()
    corpus_dir = Path(args.out_dir).expanduser().resolve()
    manifest_path = Path(args.manifest_out).expanduser().resolve()
    rng = random.Random(args.seed)
    entries: list[dict[str, Any]] = []

    for fam in STANDARD_FAMILIES:
        fam_dir = corpus_dir / "standard" / fam
        fam_dir.mkdir(parents=True, exist_ok=True)
        for i in range(200):
            entries.append(_build_standard(fam, i, fam_dir, rng))

    for fam in DIFFICULT_FAMILIES:
        fam_dir = corpus_dir / "difficult" / fam
        fam_dir.mkdir(parents=True, exist_ok=True)
        for i in range(50):
            entries.append(_build_difficult(fam, i, fam_dir, rng))

    unique_shas = len({e["sha256"] for e in entries})
    manifest = {
        "schemaVersion": 1,
        "seed": args.seed,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "totalFixtures": len(entries),
        "standardCount": sum(1 for e in entries if e["bucket"] == "standard"),
        "difficultCount": sum(1 for e in entries if e["bucket"] == "difficult"),
        "uniqueSha256Count": unique_shas,
        "standardFamilies": list(STANDARD_FAMILIES),
        "difficultFamilies": list(DIFFICULT_FAMILIES),
        "elapsedSeconds": round(time.perf_counter() - t0, 2),
        "entries": entries,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {len(entries)} fixtures ({manifest['standardCount']} standard + {manifest['difficultCount']} difficult, {unique_shas} unique SHA-256) in {manifest['elapsedSeconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
