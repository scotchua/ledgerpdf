"""Headless macOS PDFKit verification (Phase 0 gate item).

macOS Preview uses PDFKit, but this check drives PDFKit's public page-drawing
and save APIs directly. It does not claim to exercise Preview's window UI.

Two things are checked:
  1. RENDER — PDFKit sees annotations, places them versus an unmarked baseline,
     and paints the intended green appearance on flat and rotated pages.
  2. ROUND-TRIP — re-saving through PDFKit preserves
     our marks, the private /WPT_Data tape payload, bookmarks, and link targets.

macOS-only. Run:  engine/.venv/bin/python spike/check_preview.py
Exit: 0 = pass, 1 = at least one failure.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from Foundation import NSURL
from PIL import Image
import pikepdf
from pikepdf import Array, Name
from Quartz import (
    PDFDocument, kPDFDisplayBoxCropBox, CGBitmapContextCreate,
    CGBitmapContextGetData, CGColorSpaceCreateDeviceRGB,
    kCGImageAlphaPremultipliedLast, CGContextFillRect,
    CGContextScaleCTM, CGContextSetRGBFillColor, CGRectMake,
)

SPIKE = Path(__file__).resolve().parent
ROOT = SPIKE.parent
ENGINE_DIR = ROOT / "engine"
BINDER = SPIKE / "out" / "binder.pdf"
RESAVED = BINDER.parent / "binder_preview_resaved.pdf"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))


# ------------------------------------------------------------------ helpers

def engine_cli(command: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "workpaper_engine.cli"],
        input=json.dumps(command).encode(),
        capture_output=True,
        cwd=ENGINE_DIR,
        env={"PYTHONPATH": str(ENGINE_DIR), "PATH": "/usr/bin:/bin"},
        timeout=120,
    )
    try:
        return json.loads(proc.stdout.decode().strip())
    except json.JSONDecodeError:
        return {"ok": False, "error": proc.stdout.decode()[:300] + proc.stderr.decode()[:300]}


def open_doc(path: Path) -> PDFDocument:
    url = NSURL.fileURLWithPath_(str(path))
    doc = PDFDocument.alloc().initWithURL_(url)
    if doc is None:
        raise RuntimeError(f"PDFKit could not open {path}")
    return doc


def render_via_pdfkit(doc: PDFDocument, index: int, scale: float = 1.6) -> np.ndarray:
    """Draw the actual PDFKit page and its annotations into a CoreGraphics bitmap."""
    page = doc.pageAtIndex_(index)
    bounds = page.boundsForBox_(kPDFDisplayBoxCropBox)
    w, h = bounds[1]
    if page.rotation() % 180 == 90:
        w, h = h, w
    w, h = round(w * scale), round(h * scale)
    context = CGBitmapContextCreate(None, w, h, 8, w * 4,
                                   CGColorSpaceCreateDeviceRGB(),
                                   kCGImageAlphaPremultipliedLast)
    CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    CGContextFillRect(context, CGRectMake(0, 0, w, h))
    CGContextScaleCTM(context, scale, scale)
    page.drawWithBox_toContext_(kPDFDisplayBoxCropBox, context)
    pil = Image.frombytes("RGBA", (w, h),
                          CGBitmapContextGetData(context).as_buffer(w * h * 4)).convert("RGB")
    return np.asarray(pil).copy()


def unmarked_baseline() -> PDFDocument:
    """Remove just the two synthetic ticks, then draw with the same PDFKit API."""
    with pikepdf.open(BINDER) as pdf:
        for index in (0, 4):
            annots = pdf.pages[index].obj.get(Name("/Annots"), Array())
            ticks = [a for a in annots if str(a.get(Name("/WPT_Kind"), "")) == "tick"]
            if len(ticks) != 1:
                raise RuntimeError(f"expected one synthetic tick on physical page {index + 1}")
            tick_id = ticks[0].objgen
            pdf.pages[index].Annots = Array(a for a in annots if a.objgen != tick_id)
        data = BytesIO()
        pdf.save(data)
    document = PDFDocument.alloc().initWithData_(data.getvalue())
    if document is None:
        raise RuntimeError("PDFKit could not open the tick-free synthetic baseline")
    return document


def changed_centroid(marked: np.ndarray, blank: np.ndarray) -> tuple[float, float, int, tuple[int, ...]]:
    if marked.shape != blank.shape:
        return (-1.0, -1.0, 0, ())
    delta = np.max(np.abs(marked.astype(int) - blank.astype(int)), axis=2) > 30
    ys, xs = np.nonzero(delta)
    if len(xs) < 20:
        return (-1.0, -1.0, len(xs), ())
    h, w = delta.shape
    color = tuple(int(value) for value in np.median(marked[delta], axis=0))
    return (float(xs.mean()) / w, float(ys.mean()) / h, int(len(xs)), color)


def visible_ap_manifest(path: Path) -> list[tuple[int, str, str, tuple[str, ...], tuple[str, ...]]]:
    """Compare every visible WPT appearance's decoded bytes and geometry."""
    result = []
    with pikepdf.open(path) as pdf:
        for index, page in enumerate(pdf.pages):
            for annot in page.obj.get(Name("/Annots"), Array()):
                kind = str(annot.get(Name("/WPT_Kind"), ""))
                if not kind or kind == "link":
                    continue
                ap = annot.get(Name("/AP"))
                normal = ap.get(Name("/N")) if isinstance(ap, pikepdf.Dictionary) else None
                if not isinstance(normal, pikepdf.Stream):
                    result.append((index, kind, "missing", (), ()))
                    continue
                result.append((index, kind, hashlib.sha256(normal.read_bytes()).hexdigest(),
                               tuple(str(v) for v in normal.get(Name("/BBox"), Array())),
                               tuple(str(v) for v in normal.get(Name("/Matrix"), Array()))))
    return result


def tick_ap_specifies_green(path: Path) -> bool:
    with pikepdf.open(path) as pdf:
        for index in (0, 4):
            ticks = [a for a in pdf.pages[index].Annots
                     if str(a.get(Name("/WPT_Kind"), "")) == "tick"]
            if len(ticks) != 1 or b"0.13 0.55 0.13 RG" not in ticks[0].AP.N.read_bytes():
                return False
    return True


def green_centroid(img: np.ndarray) -> tuple[float, float, int]:
    r, g, b = (img[:, :, i].astype(int) for i in range(3))
    mask = (g > 110) & (g > r + 35) & (g > b + 35)
    ys, xs = np.nonzero(mask)
    if len(xs) < 20:
        return (-1.0, -1.0, len(xs))
    h, w = mask.shape
    return (float(xs.mean()) / w, float(ys.mean()) / h, int(len(xs)))


def annot_types(doc: PDFDocument, index: int) -> list[str]:
    page = doc.pageAtIndex_(index)
    out = []
    for a in page.annotations() or []:
        t = a.type()
        out.append(str(t) if t is not None else "?")
    return out


# --------------------------------------------------------------------- main

def main() -> int:
    if not BINDER.exists():
        print(f"missing {BINDER} — run spike/run_spike.py first")
        return 1

    # Guard: if the binder was mutated since run_spike.py produced it, every
    # geometry assertion below is meaningless. The known cause is opening it in
    # the macOS Preview *app*, which rewrites the file in place.
    fingerprint = BINDER.parent / "binder.sha256"
    if fingerprint.exists():
        want = fingerprint.read_text().strip()
        got = hashlib.sha256(BINDER.read_bytes()).hexdigest()
        if want != got:
            print(
                "ABORT: binder.pdf has changed since run_spike.py generated it.\n"
                "  Most likely cause: it was opened in the macOS Preview app, which\n"
                "  rewrites PDFs in place. Regenerate a clean one:\n"
                "    engine/.venv/bin/python spike/run_spike.py"
            )
            return 1

    doc = open_doc(BINDER)
    check("PDFKit opens binder", doc.pageCount() == 6, f"pageCount={doc.pageCount()}")
    blank_doc = unmarked_baseline()

    # --- 1. PDFKit sees our annotations
    check(
        "PDFKit sees tick on flat page (idx 0)",
        "Stamp" in annot_types(doc, 0), f"idx0 types={annot_types(doc, 0)}",
    )
    check(
        "PDFKit sees legacy annots on moved page (idx 1)",
        {"Square", "Text"} <= set(annot_types(doc, 1)), f"idx1 types={annot_types(doc, 1)}",
    )
    check(
        "PDFKit sees tape (idx 2)",
        "Stamp" in annot_types(doc, 2), f"idx2 types={annot_types(doc, 2)}",
    )
    check(
        "PDFKit sees link (idx 0)",
        "Link" in annot_types(doc, 0), f"idx0 types={annot_types(doc, 0)}",
    )

    # --- 2. PDFKit page drawing, compared with a tick-free PDFKit baseline.
    check("synthetic tick AP specifies green stroke", tick_ap_specifies_green(BINDER))
    for index, orientation in ((0, "flat"), (4, "rotated")):
        image = render_via_pdfkit(doc, index)
        if index == 4:
            check("PDFKit draws rotated page landscape", image.shape[1] > image.shape[0],
                  f"{image.shape[1]}x{image.shape[0]}")
        cx, cy, pixels = green_centroid(image)
        check(f"PDFKit draws the green tick on the {orientation} page",
              pixels >= 20 and abs(cx - 0.75) < 0.04 and abs(cy - 0.25) < 0.04,
              f"centroid ({cx:.3f},{cy:.3f}) px={pixels}")
        dx, dy, changed, color = changed_centroid(image, render_via_pdfkit(blank_doc, index))
        check(f"PDFKit places the {orientation} green tick against the tick-free baseline",
              changed >= 20 and abs(dx - 0.75) < 0.04 and abs(dy - 0.25) < 0.04 and
              np.allclose(color, (33, 140, 33), atol=12),
              f"changed centroid ({dx:.3f},{dy:.3f}) px={changed} median RGB={color}")

    img2 = render_via_pdfkit(doc, 2)
    h, w = img2.shape[:2]
    region = img2[int(0.54 * h):int(0.70 * h), int(0.48 * w):int(0.72 * w)]
    dark = int(np.count_nonzero(np.all(region < 120, axis=2)))
    check("PDFKit draws calculator tape", dark > 40, f"dark px in tape region: {dark}")

    # --- 3. Round-trip through PDFKit's public save API.
    wrote = doc.writeToFile_(str(RESAVED))
    check("PDFKit re-saves the binder", bool(wrote) and RESAVED.exists(), str(RESAVED))
    if not wrote:
        return report()

    reopened = open_doc(RESAVED)
    for index in (0, 4):
        cx, cy, pixels = green_centroid(render_via_pdfkit(reopened, index))
        check(f"Reopened PDFKit save retains the green tick on physical page {index + 1}",
              pixels >= 20 and abs(cx - 0.75) < 0.04 and abs(cy - 0.25) < 0.04,
              f"centroid ({cx:.3f},{cy:.3f}) px={pixels}")

    probe = engine_cli({"cmd": "probe", "path": str(RESAVED)})
    check("re-saved file still parses", probe.get("ok", False), probe.get("error", "")[:200])
    if not probe.get("ok"):
        return report()
    pages = probe["probe"]["pages"]
    outline = probe["probe"]["outline"]

    orig_probe = engine_cli({"cmd": "probe", "path": str(BINDER)})
    if not orig_probe.get("ok"):
        check("original synthetic PDF still parses", False, orig_probe.get("error", "")[:200])
        return report()
    orig = orig_probe["probe"]["pages"]
    kinds = lambda pgs: [[a["wpt_kind"] for a in p["annotations"] if a.get("wpt_kind")]
                         for p in pgs]
    expected_kinds = [["tick", "link"], [], ["tape"], ["cross", "text"], ["tick"], []]
    before_kinds, after_kinds = kinds(orig), kinds(pages)
    check("synthetic mark kinds by physical page", before_kinds == expected_kinds,
          f"before={before_kinds}")
    check(
        "marks survive PDFKit save by physical page", after_kinds == before_kinds,
        f"before={before_kinds} after={after_kinds}",
    )

    marks = [a for p in pages for a in p["annotations"] if a.get("wpt_kind")]
    tapes = [m for m in marks if m["wpt_kind"] == "tape"]
    tape_ok = bool(tapes) and tapes[0].get("wpt_data", {}).get("total") == "1150.00"
    check(
        "private /WPT_Data tape payload survives", tape_ok,
        json.dumps(tapes[0].get("wpt_data") if tapes else None)[:160],
    )

    visible = lambda pgs: [(i, a["wpt_kind"], a["has_ap"])
                           for i, p in enumerate(pgs) for a in p["annotations"]
                           if a.get("wpt_kind") and a["wpt_kind"] != "link"]
    before_visible, after_visible = visible(orig), visible(pages)
    have_ap = (all(row[2] for row in before_visible) and
               all(row[2] for row in after_visible) and
               after_visible == before_visible)
    check("visible appearance streams survive; link remains link", have_ap,
          f"before={before_visible} after={after_visible}")
    before_ap = visible_ap_manifest(BINDER)
    after_ap = visible_ap_manifest(RESAVED)
    check("all visible AP bytes and geometry survive PDFKit save",
          len(before_ap) == 5 and before_ap == after_ap,
          f"before={[(i, k, h[:12]) for i, k, h, _, _ in before_ap]} "
          f"after={[(i, k, h[:12]) for i, k, h, _, _ in after_ap]}")

    def flat(nodes, d=0):
        for n in nodes:
            yield (d, n["title"], n["dest_page"])
            yield from flat(n["children"], d + 1)

    got = list(flat(outline))
    want = [
        (0, "TaxForm-A.pdf", 0),
        (0, "SupportSchedules-B.pdf", 1),
        (1, "Schedule X", 2),
        (2, "Detail X-1", 4),
        (1, "Schedule Y", 4),
    ]
    check("bookmarks survive PDFKit save", got == want, f"got={got}")

    links = [a for a in pages[0]["annotations"] if a["subtype"] == "/Link"]
    check(
        "internal link target survives PDFKit save", len(links) == 1 and links[0].get("dest_page") == 2,
        f"dest_page={[l.get('dest_page') for l in links]}",
    )

    legacy = [a["subtype"] for a in pages[1]["annotations"]]
    check(
        "legacy annots survive PDFKit save",
        "/Square" in legacy and "/Text" in legacy, f"idx1={legacy}",
    )

    # --- 4. What exactly did the save change? (Preview is known to rewrite.)
    rot_before = [p["rotate"] for p in orig]
    rot_after = [p["rotate"] for p in pages]
    check(
        "page /Rotate preserved through save", rot_before == rot_after,
        f"before={rot_before} after={rot_after}",
    )

    def stamp_rects(pgs):
        return [
            [round(v, 1) for v in a["rect"]]
            for p in pgs for a in p["annotations"] if a.get("wpt_kind")
        ]

    rb, ra = stamp_rects(orig), stamp_rects(pages)
    check(
        "mark /Rect unmoved through save", rb == ra,
        f"before={rb} after={ra}",
    )

    return report()


def report() -> int:
    print("\n=== macOS Preview (PDFKit) verification ===")
    fails = 0
    for name, ok, detail in RESULTS:
        if not ok:
            fails += 1
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))
    print(f"\n{len(RESULTS) - fails}/{len(RESULTS)} checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
