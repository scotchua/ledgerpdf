"""Exercise Edit a copy through the frozen engine inside a local Mac bundle."""
from __future__ import annotations

import base64
import ctypes
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess

from PIL import Image, ImageChops, ImageOps
import pikepdf
import pypdfium2 as pdfium
from pypdfium2 import raw
import reportlab
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas


ROOT = Path(__file__).resolve().parents[1]
SIDECAR = ROOT / "app/release/mac-arm64/LedgerPDF.app/Contents/Resources/engine/workpaper-engine"
FROZEN_FONTS = SIDECAR.parent / "_internal/reportlab/fonts"
INSTALLED_FONTS = Path(reportlab.__file__).parent / "fonts"
OUT = ROOT / "spike/out/packaged-edit-copy"


def call(command: dict) -> dict:
    run = subprocess.run([str(SIDECAR)], input=json.dumps(command).encode(),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                         timeout=30)
    assert run.returncode == 0, (command["cmd"], run.stdout[-1000:], run.stderr[-1000:])
    reply = json.loads(run.stdout)
    assert reply["ok"] is True, reply
    return reply["result"]


def make_source(path: Path, vera: bool) -> None:
    c = Canvas(str(path), pagesize=(500, 400), invariant=1)
    if vera:
        font = Path(reportlab.__file__).parent / "fonts/Vera.ttf"
        pdfmetrics.registerFont(TTFont("PackagedEditVera", str(font)))
        c.setFont("PackagedEditVera", 15)
    else:
        c.setFont("Helvetica", 15)
    c.drawString(64, 300, "January invoice")
    c.drawString(360, 300, "8,175.00")
    c.drawString(64, 250, "February receipt")
    c.drawString(360, 250, "8,175.00")
    c.showPage()
    c.drawString(64, 250, "Untouched control page")
    c.save()


def text(path: Path, index: int) -> str:
    with pdfium.PdfDocument(path) as pdf:
        return pdf[index].get_textpage().get_text_bounded()


def pixels(path: Path, index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as pdf:
        return pdf[index].render(scale=2).to_pil().convert("RGB")


def accent_mask(filename: Path, *, check_font: bool) -> Image.Image:
    with pdfium.PdfDocument(filename) as doc:
        page = doc[0]
        textpage = page.get_textpage()
        if check_font:
            run, = [obj for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], textpage=textpage)
                    if obj.extract().strip() == "8,275.00 é"]
            font = run.get_font()
            size = ctypes.c_size_t()
            assert raw.FPDFFont_GetFontData(font.raw, None, 0, ctypes.byref(size)) and size.value
            data = (ctypes.c_ubyte * size.value)()
            assert raw.FPDFFont_GetFontData(font.raw, data, size.value, ctypes.byref(size))
            assert bytes(data) == (FROZEN_FONTS / "Vera.ttf").read_bytes()
        index, = [i for i in range(textpage.count_chars()) if textpage.get_text_range(i, 1) == "é"]
        left, bottom, right, top = textpage.get_charbox(index)
        height = page.get_height()
        crop = page.render(scale=4).to_pil().convert("L").crop((
            int(left*4)-1, int((height-top)*4)-1, int(right*4)+2, int((height-bottom)*4)+2))
    mask = ImageOps.invert(crop).point(lambda gray: 255 if gray > 64 else 0)
    bounds = mask.getbbox()
    assert bounds and bounds[2]-bounds[0] > 10 and bounds[3]-bounds[1] > 20
    return mask.crop(bounds).resize((64, 96), Image.Resampling.NEAREST)


def check(vera: bool) -> None:
    kind = "vera" if vera else "helvetica"
    source, edited, restored = (OUT / f"{kind}-{suffix}.pdf"
                                for suffix in ("source", "edited", "restored"))
    for path in (source, edited, restored):
        path.unlink(missing_ok=True)
    make_source(source, vera)
    original = source.read_bytes()
    if vera:
        # ReportLab embeds a used-glyph subset. U+00E9 is absent from that
        # subset's ToUnicode mapping and has to come from packaged full Vera.
        with pikepdf.open(source) as pdf:
            fonts = pdf.pages[0].obj["/Resources"]["/Font"]
            vera_font = next(f for f in fonts.values() if "BitstreamVeraSans" in str(f["/BaseFont"]))
            assert b"00E9" not in vera_font["/ToUnicode"].read_bytes().upper()
    listing = call({"cmd": "edit_copy_targets", "path": str(source), "pageIndex": 0})
    assert listing["sha256"] == sha256(original).hexdigest()
    targets = [t for t in listing["targets"] if t["text"] == "8,175.00"]
    assert len(targets) == 2 and targets[0]["id"] != targets[1]["id"]
    target = next(t for t in targets if "February receipt" in t["row"])
    replacement = "8,275.00 é" if vera else "8,275.00"
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["sha256"], "replacement": replacement}
    preview = call({"cmd": "edit_copy_preview", **spec})
    assert preview["before"] == "8,175.00" and preview["after"] == replacement
    for key in ("beforeImage", "afterImage"):
        assert base64.b64decode(preview[key]).startswith(b"\x89PNG")
    applied = call({"cmd": "edit_copy_apply", **spec, "previewId": preview["previewId"],
                    "output": str(edited), "actor": "user", "who": "packaged-smoke"})
    assert source.read_bytes() == original
    assert applied["parentSha256"] == listing["sha256"]
    assert applied["outputSha256"] == sha256(edited.read_bytes()).hexdigest()
    edited_text = text(edited, 0)
    assert edited_text.count("8,175.00") == 1, edited_text
    assert replacement in edited_text, edited_text
    assert "January invoice" in edited_text and "February receipt" in edited_text
    assert pixels(source, 1).tobytes() == pixels(edited, 1).tobytes()
    delta = ImageChops.difference(pixels(source, 0), pixels(edited, 0))
    bounds = delta.getbbox()
    assert bounds and bounds[0] >= 715 and bounds[1] >= 270 and bounds[3] < 325, bounds
    if vera:
        # Generate an independent glyph through ReportLab rather than the
        # native editing path. Compare the actual accent shape, not just text.
        reference = OUT / "reference-accent.pdf"
        control = Canvas(str(reference), pagesize=(500, 400), invariant=1)
        control.setFont("PackagedEditVera", 15)
        control.drawString(360, 250, replacement)
        control.save()
        expected = accent_mask(reference, check_font=False)
        actual = accent_mask(edited, check_font=True)
        shared = sum(ImageChops.darker(expected, actual).histogram()[1:])
        union = sum(ImageChops.lighter(expected, actual).histogram()[1:])
        assert shared / union > 0.85, (shared, union)
    recovered = call({"cmd": "edit_copy_restore", "path": str(edited),
                      "expectedSha256": applied["outputSha256"],
                      "originalPath": str(source), "output": str(restored)})
    assert recovered["outputSha256"] == listing["sha256"]
    assert restored.read_bytes() == original
    print(f"{kind}: duplicate target, preview PNGs, rendered replacement, unchanged page 2, and byte-exact restore OK")


if __name__ == "__main__":
    assert SIDECAR.is_file(), SIDECAR
    for name in ("Vera.ttf", "bitstream-vera-license.txt"):
        assert (FROZEN_FONTS / name).read_bytes() == (INSTALLED_FONTS / name).read_bytes(), name
    OUT.mkdir(parents=True, exist_ok=True)
    check(False)
    check(True)
