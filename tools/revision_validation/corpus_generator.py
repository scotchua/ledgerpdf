#!/usr/bin/env python3
"""Independent, deterministic 12-family synthetic corpus generator for revision
comparison and workpaper rollforward validation.

CRITICAL: This module NEVER imports `workpaper_engine.revision`. All ground-truth
page mappings, ambiguous sets, expected financial values, and refusal verdicts are
emitted directly from the generator's source specifications.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

FAMILIES = (
    "inserted_cover_shift",
    "reordered_sections",
    "split_merged_pages",
    "rotated_scans_16",
    "offset_crop_userunit",
    "mixed_noisy_scans",
    "repeated_headings_forms",
    "financial_sign_edges",
    "identical_labels_shifted",
    "workpaper_rollforward",
    "annotations_forms_hidden",
    "negative_controls",
)


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _draw_page(
    c: canvas.Canvas,
    *,
    title: str,
    subtitle: str,
    lines: list[str],
    size: tuple[float, float] = letter,
    bg_tint: tuple[float, float, float] | None = None,
    invisible_text: str | None = None,
    extra_rect: tuple[float, float, float, float] | None = None,
) -> None:
    c.setPageSize(size)
    if bg_tint is not None:
        c.setFillColorRGB(*bg_tint)
        c.rect(0, 0, size[0], size[1], fill=1, stroke=0)
    c.setFillColorRGB(0.05, 0.05, 0.05)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(64, size[1] - 64, title)
    c.setFont("Helvetica", 10)
    c.drawString(64, size[1] - 84, subtitle)
    c.setLineWidth(0.75)
    c.line(64, size[1] - 92, size[0] - 64, size[1] - 92)
    y = size[1] - 118
    for ln in lines:
        c.drawString(64, y, ln)
        y -= 16
        if y < 60:
            break
    if extra_rect is not None:
        c.setFillColorRGB(0.2, 0.45, 0.75)
        c.rect(*extra_rect, fill=1, stroke=0)
    if invisible_text:
        t = c.beginText(64, 40)
        t.setTextRenderMode(3)  # invisible
        t.setFont("Helvetica", 8)
        t.textLine(invisible_text)
        c.drawText(t)
    c.showPage()


def _make_scan_image(text_lines: list[str], *, rng: random.Random, noise_level: int = 12, size=(600, 776)) -> Image.Image:
    img = Image.new("RGB", size, (250, 249, 246))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    y = 48
    for ln in text_lines:
        draw.text((48, y), ln, fill=(20, 20, 20), font=font)
        y += 28
    draw.rectangle([40, 36, size[0] - 40, size[1] - 36], outline=(40, 40, 40), width=2)
    if noise_level > 0:
        arr = np.asarray(img, dtype=np.int16)
        seed_rng = np.random.default_rng(rng.randint(0, 2**31 - 1))
        noise = seed_rng.integers(-noise_level, noise_level + 1, size=arr.shape)
        arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)
    return img


def _draw_scan_page(c: canvas.Canvas, img: Image.Image, size=(612, 792)) -> None:
    c.setPageSize(size)
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    c.drawImage(ImageReader(buf), 0, 0, width=size[0], height=size[1])
    c.showPage()


def _set_page_labels(path: Path, labels: list[str]) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        nums = []
        for idx, lbl in enumerate(labels):
            nums.append(idx)
            nums.append(Dictionary(P=lbl))
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array(nums))
        pdf.save(path)


def _apply_geometry(
    path: Path,
    rotations: list[int] | None = None,
    crops: list[tuple[float, float, float, float] | None] | None = None,
    user_units: list[float | None] | None = None,
) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for i, pg in enumerate(pdf.pages):
            if rotations and i < len(rotations):
                pg.obj[Name("/Rotate")] = rotations[i]
            if crops and i < len(crops) and crops[i] is not None:
                pg.obj[Name("/CropBox")] = Array(list(crops[i]))
            if user_units and i < len(user_units) and user_units[i] is not None:
                pg.obj[Name("/UserUnit")] = float(user_units[i])
        pdf.save(path)


def _build_pair(family: str, split: str, idx: int, base_dir: Path, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    pair_id = f"{family}_{split}_{idx:02d}"
    pdir = base_dir / split / pair_id
    pdir.mkdir(parents=True, exist_ok=True)
    before = pdir / "before.pdf"
    after = pdir / "after.pdf"
    expected: dict[str, Any] = {
        "pairId": pair_id,
        "family": family,
        "split": split,
        "unambiguousMappings": [],  # list of [beforeIdx, afterIdx, expectedKind]
        "expectedAdded": [],
        "expectedRemoved": [],
        "expectedGroups": [],
        "expectedAmbiguousBefore": [],
        "expectedAmbiguousAfter": [],
        "expectedAmounts": [],
        "expectedRefusal": None,
        "rotationCombos": [],
    }

    if family == "inserted_cover_shift":
        n_body = 4 + (idx % 3)
        tag = f"ICS-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        _draw_page(ca, title=f"Revised Transmittal Cover ({tag})", subtitle="Inserted Cover Sheet",
                   lines=[f"Packet revision 2026-{idx}", "Prepared for comparative review."])
        expected["expectedAdded"] = [0]
        for p in range(n_body):
            amt = f"${(1200 + p * 350 + idx * 17):,.2f}"
            lines = [f"AnchorToken: {tag}-SEC-{p+1}", f"Description: Workpaper section {p+1}", f"Balance: {amt}", f"Tie-out ref WP-{p+10}"]
            _draw_page(cb, title=f"Schedule {p+1} — {tag}", subtitle=f"FY2025 Section {p+1}", lines=lines)
            after_lines = list(lines)
            kind = "equal"
            if p == 1:
                after_lines[2] = f"Balance: ${(1200 + p * 350 + idx * 17 + 0.01):,.2f}"
                kind = "modified"
            _draw_page(ca, title=f"Schedule {p+1} — {tag}", subtitle=f"FY2025 Section {p+1}", lines=after_lines)
            expected["unambiguousMappings"].append([p, p + 1, kind])
        cb.save()
        ca.save()
        _set_page_labels(before, [f"A-{p+1}" for p in range(n_body)])
        _set_page_labels(after, ["COV"] + [f"A-{p+1}" for p in range(n_body)])

    elif family == "reordered_sections":
        n = 5
        tag = f"ORD-{split}-{idx}"
        perm = list(range(n))
        rng.shuffle(perm)
        if perm == list(range(n)):
            perm = perm[1:] + perm[:1]
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        bodies = [
            (f"Section {chr(65+p)} — {tag}", f"Unique Key {tag}-K{p}",
             [f"UniqueHeading {tag}-H{p}", f"Line item {p} alpha: ${100*(p+1)+idx}.00", f"Footnote ref FN-{tag}-{p}"])
            for p in range(n)
        ]
        for p in range(n):
            t, sub, lns = bodies[p]
            _draw_page(cb, title=t, subtitle=sub, lines=lns)
        for after_p, before_p in enumerate(perm):
            t, sub, lns = bodies[before_p]
            _draw_page(ca, title=t, subtitle=sub, lines=lns)
            expected["unambiguousMappings"].append([before_p, after_p, "moved" if before_p != after_p else "equal"])
        cb.save()
        ca.save()

    elif family == "split_merged_pages":
        tag = f"SPM-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        # Page 0 splits into 0 & 1 in after; pages 1 & 2 merge into page 2 in after
        p0_lines = [f"SplitAnchor {tag}-P0 Part 1 Revenue Alpha $1,100.00", f"SplitAnchor {tag}-P0 Part 2 Expense Beta $450.00"]
        p1_lines = [f"MergeAnchor {tag}-M1 Assets Cash $900.00"]
        p2_lines = [f"MergeAnchor {tag}-M2 Liabilities AP $300.00"]
        p3_lines = [f"SteadyAnchor {tag}-ST Summary Net $1,250.00"]
        _draw_page(cb, title=f"Combined Detail {tag}", subtitle="Before split", lines=p0_lines)
        _draw_page(cb, title=f"Merge Part A {tag}", subtitle="Assets", lines=p1_lines)
        _draw_page(cb, title=f"Merge Part B {tag}", subtitle="Liabilities", lines=p2_lines)
        _draw_page(cb, title=f"Executive Summary {tag}", subtitle="Unchanged", lines=p3_lines)
        _draw_page(ca, title=f"Combined Detail {tag} (1/2)", subtitle="Split part 1", lines=[p0_lines[0]])
        _draw_page(ca, title=f"Combined Detail {tag} (2/2)", subtitle="Split part 2", lines=[p0_lines[1]])
        _draw_page(ca, title=f"Merged Balance {tag}", subtitle="Assets + Liabilities", lines=p1_lines + p2_lines)
        _draw_page(ca, title=f"Executive Summary {tag}", subtitle="Unchanged", lines=p3_lines)
        cb.save()
        ca.save()
        expected["unambiguousMappings"].append([3, 3, "equal"])
        expected["expectedGroups"].append({"kind": "split", "before": [0], "after": [0, 1]})
        expected["expectedGroups"].append({"kind": "merge", "before": [1, 2], "after": [2]})

    elif family == "rotated_scans_16":
        tag = f"ROT-{split}-{idx}"
        rot_before = [0, 90, 180, 270][idx % 4]
        rot_after = [0, 90, 180, 270][(idx // 4 + idx) % 4]
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        for p in range(3):
            txt = [f"SCAN-{tag}-PAGE-{p+1}", f"Vendor Invoice #{4000+idx*10+p}", f"Total Due: ${500+p*250+idx}.00"]
            img = _make_scan_image(txt, rng=rng, noise_level=4)
            _draw_scan_page(cb, img)
            _draw_scan_page(ca, img)
            expected["unambiguousMappings"].append([p, p, "equal"])
        cb.save()
        ca.save()
        _apply_geometry(before, rotations=[rot_before] * 3)
        _apply_geometry(after, rotations=[rot_after] * 3)
        expected["rotationCombos"].append([rot_before, rot_after])

    elif family == "offset_crop_userunit":
        tag = f"GEO-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=(720, 900), invariant=1)
        ca = canvas.Canvas(str(after), pagesize=(720, 900), invariant=1)
        for p in range(3):
            lns = [f"GeometryAnchor {tag}-G{p}", f"Offset crop verification page {p+1}", f"Figure: ${2000+p*100+idx}.00"]
            _draw_page(cb, title=f"Crop Test {tag} P{p+1}", subtitle="Nonzero CropBox", lines=lns, size=(720, 900))
            _draw_page(ca, title=f"Crop Test {tag} P{p+1}", subtitle="Nonzero CropBox", lines=lns, size=(720, 900))
            expected["unambiguousMappings"].append([p, p, "equal"])
        cb.save()
        ca.save()
        _apply_geometry(before, crops=[(36, 48, 648, 840)] * 3, user_units=[1.0, 1.5, 2.0])
        _apply_geometry(after, crops=[(48, 48, 660, 840)] * 3, user_units=[1.0, 1.5, 2.0])

    elif family == "mixed_noisy_scans":
        tag = f"MIX-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        _draw_page(cb, title=f"Native Lead Sheet {tag}", subtitle="Clean white", lines=[f"Lead {tag}", "Cash: $10,000.00"])
        _draw_page(ca, title=f"Native Lead Sheet {tag}", subtitle="Tinted background",
                   lines=[f"Lead {tag}", "Cash: $10,000.00"], bg_tint=(0.96, 0.96, 0.92))
        s_img_b = _make_scan_image([f"Bank Statement {tag}", "Ending Balance $4,321.00"], rng=rng, noise_level=6)
        s_img_a = _make_scan_image([f"Bank Statement {tag}", "Ending Balance $4,321.00"], rng=rng, noise_level=14)
        _draw_scan_page(cb, s_img_b)
        _draw_scan_page(ca, s_img_a)
        _draw_page(cb, title=f"Support {tag}-S3", subtitle="Native", lines=[f"UniqueSupport {tag}-S3", "Prepaid: $775.00"])
        _draw_page(ca, title=f"Support {tag}-S3", subtitle="Native", lines=[f"UniqueSupport {tag}-S3", "Prepaid: $775.00"])
        cb.save()
        ca.save()
        expected["unambiguousMappings"] = [[0, 0, "equal"], [2, 2, "equal"]]

    elif family == "repeated_headings_forms":
        tag = f"AMB-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        # Unique anchor page 0, then TWO identical blank/template pages 1 & 2 -> MUST stay unresolved!
        _draw_page(cb, title=f"Cover {tag}", subtitle="Unique anchor", lines=[f"UniqueCover {tag}", "Index"])
        _draw_page(ca, title=f"Cover {tag}", subtitle="Unique anchor", lines=[f"UniqueCover {tag}", "Index"])
        for _ in range(2):
            _draw_page(cb, title="Form W-9 Template", subtitle="Standard blank", lines=["Name: ____________", "TIN: ____________"])
            _draw_page(ca, title="Form W-9 Template", subtitle="Standard blank", lines=["Name: ____________", "TIN: ____________"])
        # Reused blank page
        cb.showPage()
        ca.showPage()
        cb.save()
        ca.save()
        expected["unambiguousMappings"] = [[0, 0, "equal"]]
        expected["expectedAmbiguousBefore"] = [1, 2, 3]
        expected["expectedAmbiguousAfter"] = [1, 2, 3]

    elif family == "financial_sign_edges":
        tag = f"FIN-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        before_rows = [
            "Schedule: Trial Balance Comparison",
            "Description                  FY2025        FY2024",
            "Cash                          1,000.00      900.00",
            "Accounts Receivable             500.00      500.00",
            "Allowance for Doubtful       (  250.00 )    (100.00)",
            "Adjustment Entry             -  125.00      0.00",
            "Suspense Balance                75.00 CR    75.00 DR",
            "Prior Year Memo                 —           20.00",
            "Empty Line",
            "Zero Line                        0.00       0.00",
            "Total                         1,200.00    1,395.00",
        ]
        after_rows = [
            "Schedule: Trial Balance Comparison",
            "Description                  FY2025        FY2024",
            "Cash                          1,000.01      900.00",   # one-cent change
            "Accounts Receivable             500.00      500.00",   # unchanged
            "Allowance for Doubtful       (  250.00 )    (100.00)", # spaced parens unchanged
            "Adjustment Entry                125.00      0.00",   # sign flip (-125 -> +125)
            "Suspense Balance                75.00 DR    75.00 CR", # CR/DR flip
            "Prior Year Memo                  0.00       20.00",   # em-dash vs zero
            "Empty Line",
            "Zero Line                        0.00       0.00",
            "Total                         1,450.01    1,395.00",   # subtotal change
        ]
        _draw_page(cb, title=f"Financial Edges {tag}", subtitle="FY2025 vs FY2024", lines=before_rows)
        _draw_page(ca, title=f"Financial Edges {tag}", subtitle="FY2025 vs FY2024", lines=after_rows)
        cb.save()
        ca.save()
        expected["unambiguousMappings"] = [[0, 0, "modified"]]
        expected["expectedAmounts"] = [
            {"label": "Cash", "beforeCents": 100000, "afterCents": 100001, "deltaCents": 1},
            {"label": "Adjustment Entry", "beforeCents": -12500, "afterCents": 12500, "deltaCents": 25000},
            {"label": "Total", "beforeCents": 120000, "afterCents": 145001, "deltaCents": 25001},
        ]

    elif family == "identical_labels_shifted":
        tag = f"LBL-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        _draw_page(cb, title=f"Division East {tag}", subtitle="Period Q1", lines=[f"EastAnchor {tag}", "Total Revenue   8,175.00", "Net Income      1,000.00"])
        _draw_page(cb, title=f"Division West {tag}", subtitle="Period Q1", lines=[f"WestAnchor {tag}", "Total Revenue   8,175.00", "Net Income      2,500.00"])
        _draw_page(ca, title=f"Division East {tag}", subtitle="Period Q1", lines=[f"EastAnchor {tag}", "New Intro Row      0.00", "Total Revenue   8,175.00", "Net Income      1,000.00"])
        _draw_page(ca, title=f"Division West {tag}", subtitle="Period Q1", lines=[f"WestAnchor {tag}", "Total Revenue   8,200.00", "Net Income      2,525.00"])
        cb.save()
        ca.save()
        expected["unambiguousMappings"] = [[0, 0, "modified"], [1, 1, "modified"]]
        expected["expectedAmounts"] = [
            {"page": 1, "label": "Total Revenue", "beforeCents": 817500, "afterCents": 820000, "deltaCents": 2500},
        ]

    elif family == "workpaper_rollforward":
        tag = f"WRF-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        _draw_page(ca, title=f"Revised Cover {tag}", subtitle="2026 Packet", lines=["Packet v2 cover inserted."])
        _draw_page(cb, title=f"WP A-1 Cash {tag}", subtitle="FY2025", lines=[f"WPAnchor {tag}-A1", "Operating Cash: $8,175.00", "Open Variance: $250.00"])
        _draw_page(ca, title=f"WP A-1 Cash {tag}", subtitle="FY2025", lines=[f"WPAnchor {tag}-A1", "Operating Cash: $8,175.00", "Open Variance: $250.00"])
        _draw_page(cb, title=f"WP A-2 AR {tag}", subtitle="FY2025", lines=[f"WPAnchor {tag}-A2", "Trade AR: $5,000.00"])
        _draw_page(ca, title=f"WP A-2 AR {tag}", subtitle="FY2025", lines=[f"WPAnchor {tag}-A2", "Trade AR: $5,150.00"])
        cb.save()
        ca.save()
        expected["expectedAdded"] = [0]
        expected["unambiguousMappings"] = [[0, 1, "equal"], [1, 2, "modified"]]

    elif family == "annotations_forms_hidden":
        tag = f"AFH-{split}-{idx}"
        cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
        ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
        _draw_page(cb, title=f"Annotated Form {tag}", subtitle="With hidden text & action",
                   lines=[f"FormAnchor {tag}", "Visible label: Approved"], invisible_text="HIDDEN_BEFORE_ONLY")
        _draw_page(ca, title=f"Annotated Form {tag}", subtitle="With hidden text & action",
                   lines=[f"FormAnchor {tag}", "Visible label: Approved"], invisible_text="HIDDEN_AFTER_CHANGED")
        cb.save()
        ca.save()
        with pikepdf.open(after, allow_overwriting_input=True) as pdf:
            p0 = pdf.pages[0].obj
            annot = pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=Array([450, 700, 470, 720]),
                Contents="Added review note", T="Reviewer", NM=f"afh-{idx}", P=p0
            ))
            p0[Name("/Annots")] = Array([annot])
            pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('do-not-run')")
            pdf.save(after)
        expected["unambiguousMappings"] = [[0, 0, "modified"]]

    elif family == "negative_controls":
        tag = f"NEG-{split}-{idx}"
        if idx % 3 == 0:
            # Encrypted PDF negative control
            cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
            ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
            _draw_page(cb, title=f"Normal {tag}", subtitle="Unencrypted", lines=["Line 1"])
            _draw_page(ca, title=f"Encrypted {tag}", subtitle="Encrypted", lines=["Secret"])
            cb.save()
            ca.save()
            with pikepdf.open(after, allow_overwriting_input=True) as pdf:
                pdf.save(after, encryption=pikepdf.Encryption(user="synthetic", owner="synthetic"))
            expected["expectedRefusal"] = "encrypted"
        elif idx % 3 == 1:
            # Malformed PDF negative control
            cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
            _draw_page(cb, title=f"Normal {tag}", subtitle="Valid", lines=["Valid page"])
            cb.save()
            after.write_bytes(b"%PDF-1.4\n1 0 obj << /Broken \n%%EOF\n")
            expected["expectedRefusal"] = "malformed"
        else:
            # Completely unrelated PDFs negative control
            cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
            ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
            _draw_page(cb, title=f"Alpha Zoology {tag}", subtitle="Species A", lines=["Elephant habitat study 1998"])
            _draw_page(ca, title=f"Omega Botany {tag}", subtitle="Species Z", lines=["Desert cactus irrigation 2040"])
            cb.save()
            ca.save()
            expected["expectedRemoved"] = [0]
            expected["expectedAdded"] = [0]

    return {
        **expected,
        "beforePath": str(before.relative_to(base_dir)),
        "afterPath": str(after.relative_to(base_dir)),
        "beforeSha256": _sha(before),
        "afterSha256": _sha(after),
    }


def generate_corpus(out_dir: Path, *, per_family_per_split: int = 5, seed: int = 20261221) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs: list[dict[str, Any]] = []
    counter = 0
    for family in FAMILIES:
        for split in ("dev", "holdout"):
            for idx in range(per_family_per_split):
                counter += 1
                pairs.append(_build_pair(family, split, idx, out_dir, seed + counter * 31))
    manifest = {
        "schemaVersion": 1,
        "seed": seed,
        "familyCount": len(FAMILIES),
        "families": list(FAMILIES),
        "pairCount": len(pairs),
        "devCount": sum(1 for p in pairs if p["split"] == "dev"),
        "holdoutCount": sum(1 for p in pairs if p["split"] == "holdout"),
        "pairs": pairs,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--per-split", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20261221)
    args = parser.parse_args()
    m = generate_corpus(args.out_dir, per_family_per_split=args.per_split, seed=args.seed)
    print(json.dumps({
        "ok": True,
        "pairCount": m["pairCount"],
        "familyCount": m["familyCount"],
        "devCount": m["devCount"],
        "holdoutCount": m["holdoutCount"],
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
