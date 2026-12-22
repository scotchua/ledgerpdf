"""Phase 1 tests: space-usage analyzer, image/font dedup, downsampling, 6 profiles, accounting binder."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import zlib

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine import session_store
from workpaper_engine.production.common import (
    ProductionRefusal,
    build_accounting_regression_binder,
    extract_all_text,
)
from workpaper_engine.production.optimizer import (
    OPTIMIZATION_PROFILES,
    analyze_space_usage,
    optimize_pdf,
)


def _make_image_pdf(path: Path, *, duplicate_pages: int = 3, add_thumbnail: bool = True, add_orphan: bool = True) -> Path:
    rng = np.random.default_rng(42)
    arr = rng.integers(30, 230, size=(600, 600, 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    png = buf.getvalue()

    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for i in range(duplicate_pages):
        c.setFont("Helvetica", 12)
        c.drawString(54, 738, f"Page {i + 1} — Balance $8,175.00")
        c.drawImage(ImageReader(BytesIO(png)), 54, 180, width=400, height=400)
        c.showPage()
    c.save()

    # Inject duplicate distinct image XObjects + thumbnail + unreachable object
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        raw_px = arr.tobytes()
        for idx, page in enumerate(pdf.pages):
            if idx > 0:
                dup = pdf.make_stream(zlib.compress(raw_px, level=1))
                dup[Name("/Type")] = Name("/XObject")
                dup[Name("/Subtype")] = Name("/Image")
                dup[Name("/Width")] = 600
                dup[Name("/Height")] = 600
                dup[Name("/ColorSpace")] = Name("/DeviceRGB")
                dup[Name("/BitsPerComponent")] = 8
                dup[Name("/Filter")] = Name("/FlateDecode")
                res = page.obj.get("/Resources")
                xo = res.get("/XObject")
                for k in list(xo.keys()):
                    if xo[k].get("/Subtype") == Name("/Image"):
                        xo[k] = dup
            if add_thumbnail and idx == 0:
                thumb = pdf.make_stream(b"x" * 2048)
                thumb[Name("/Width")] = 32
                thumb[Name("/Height")] = 32
                thumb[Name("/ColorSpace")] = Name("/DeviceGray")
                thumb[Name("/BitsPerComponent")] = 8
                page.obj[Name("/Thumb")] = thumb
        if add_orphan:
            # Save first, then attach an unreferenced indirect object via raw incremental append
            pass
        pdf.save(str(path))
    if add_orphan:
        raw = path.read_bytes()
        with pikepdf.open(BytesIO(raw)) as pdf_tmp:
            next_obj = max((o.objgen[0] for o in pdf_tmp.objects if o.objgen[0] > 0), default=1) + 1
            root_num, root_gen = pdf_tmp.Root.objgen
            info_ref = f"/Info {pdf_tmp.trailer['/Info'].objgen[0]} {pdf_tmp.trailer['/Info'].objgen[1]} R " if "/Info" in pdf_tmp.trailer and pdf_tmp.trailer["/Info"].objgen != (0, 0) else ""
            orig_size = int(pdf_tmp.trailer["/Size"])
        m_prev = __import__("re").search(rb"startxref\s+(\d+)", raw)
        prev_xref = int(m_prev.group(1))
        obj_offset = len(raw)
        obj_bytes = f"{next_obj} 0 obj\n<< /Orphan ({'unused ' * 40}) >>\nendobj\n".encode("ascii")
        xref_offset = obj_offset + len(obj_bytes)
        inc_xref = (
            f"xref\n{next_obj} 1\n{obj_offset:010d} 00000 n \n"
            f"trailer\n<< /Size {max(orig_size, next_obj) + 1} /Root {root_num} {root_gen} R {info_ref}/Prev {prev_xref} >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
        path.write_bytes(raw + obj_bytes + inc_xref)
    return path


def _make_duplicate_font_pdf(path: Path) -> Path:
    import reportlab
    candidates = [
        Path(__file__).resolve().parents[1] / "workpaper_engine" / "reference_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    ]
    font_path = next((p for p in candidates if p.is_file()), None)
    if font_path is None:
        pytest.skip("No embedded TTF test font present")
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawString(54, 720, "Font dedup test $1,234.56")
    c.showPage()
    c.save()
    font_bytes = zlib.compress(font_path.read_bytes(), level=1)
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        for i in (1, 2):
            fs = pdf.make_stream(font_bytes)
            fs[Name("/Filter")] = Name("/FlateDecode")
            fs[Name("/Length1")] = len(font_path.read_bytes())
            desc = pdf.make_indirect(Dictionary(Type=Name("/FontDescriptor"), FontName=Name(f"/DupFont{i}"), FontFile2=fs))
            fdict = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/TrueType"), BaseFont=Name(f"/DupFont{i}"), FontDescriptor=desc))
            pdf.pages[0].obj["/Resources"]["/Font"][Name(f"/FDup{i}")] = fdict
        pdf.save(str(path))
    return path


def test_space_usage_analyzer_reports_pages_duplicates_and_orphans(tmp_path: Path):
    src = _make_image_pdf(tmp_path / "heavy.pdf")
    report = analyze_space_usage(src)
    assert report["pageCount"] == 3
    assert len(report["pages"]) == 3
    assert report["duplicateImages"], "Expected duplicate image detection"
    assert report["duplicateImageSavingsBytes"] > 0
    assert report["thumbnailCount"] == 1
    assert report["unreachableObjectCount"] >= 1
    assert report["categories"]["images"] > 0


def test_duplicate_font_program_detection_and_consolidation(tmp_path: Path):
    src = _make_duplicate_font_pdf(tmp_path / "dupfont.pdf")
    before = analyze_space_usage(src)
    assert before["duplicateFonts"], "Expected duplicate font stream detection"
    out = tmp_path / "dupfont_opt.pdf"
    res = optimize_pdf(src, out, profile="archive")
    assert res["consolidatedFonts"] >= 1
    assert res["afterBytes"] < res["beforeBytes"]
    assert res["searchableTextPreserved"] is True


@pytest.mark.parametrize("profile", list(OPTIMIZATION_PROFILES.keys()))
def test_all_six_profiles_preserve_text_and_report_metrics(tmp_path: Path, profile: str):
    src = _make_image_pdf(tmp_path / f"src_{profile}.pdf")
    orig_sha = sha256(src.read_bytes()).hexdigest()
    out = tmp_path / f"out_{profile}.pdf"
    res = optimize_pdf(src, out, profile=profile)
    assert out.is_file()
    assert sha256(src.read_bytes()).hexdigest() == orig_sha
    assert res["searchableTextPreserved"] is True
    assert res["afterBytes"] < res["beforeBytes"]
    assert res["visualComparisonPage1"]["percentPixelsDiffGt4"] < 100.0
    if profile == "archive":
        assert res["visualComparisonPage1"]["mse"] == 0.0
    if profile == "smallest":
        assert res["thumbnailsRemoved"] == 1
        assert res["metadataCleaned"] is True


def test_monochrome_and_custom_jpeg_quality(tmp_path: Path):
    src = _make_image_pdf(tmp_path / "mono_src.pdf", duplicate_pages=1, add_thumbnail=False, add_orphan=False)
    out = tmp_path / "mono_out.pdf"
    res = optimize_pdf(src, out, profile="screen", options={"monochromeMode": True, "monoDpi": 120})
    assert res["imageStats"]["monochromeConverted"] >= 1
    assert res["searchableTextPreserved"] is True


def test_signed_pdf_refused_and_stale_sha_refused(tmp_path: Path):
    src = _make_image_pdf(tmp_path / "signed.pdf", duplicate_pages=1)
    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=Dictionary(Type=Name("/Sig")))
        pdf.save(str(src))
    with pytest.raises(ProductionRefusal) as exc_sig:
        optimize_pdf(src, tmp_path / "out.pdf", profile="email")
    assert exc_sig.value.code == "SIGNED_PDF"

    plain = _make_image_pdf(tmp_path / "plain.pdf", duplicate_pages=1)
    with pytest.raises(ProductionRefusal) as exc_sha:
        optimize_pdf(plain, tmp_path / "out2.pdf", profile="email", expected_sha256="0" * 64)
    assert exc_sha.value.code == "SOURCE_CHANGED"


def test_accounting_regression_binder_survives_optimization(tmp_path: Path):
    fx = build_accounting_regression_binder(tmp_path / "binder_fx")
    src = Path(fx["binderPath"])
    out = tmp_path / "binder_opt.pdf"
    res = optimize_pdf(src, out, profile="office")
    assert res["sessionPreserved"] is True
    assert res["searchableTextPreserved"] is True
    texts = "\n".join(extract_all_text(out.read_bytes()))
    assert texts.count("$8,175.00") >= 2
    assert "(1,250.00)" in texts
    assert "475.25-" in texts
    assert "310.00 CR" in texts
    assert "250.00" in texts
    with pikepdf.open(str(out)) as pdf:
        sess = session_store.read_session(pdf)["session"]
    assert len(sess["sources"]) == 2
    assert [s["name"] for s in sess["sources"]] == ["schedule.pdf", "schedule.pdf"]
    assert len(sess["tapes"]) == 1
    assert any(e["id"] == "fx_open_250" and e.get("disposition") is None for e in sess["footingExceptions"])
    assert any(e["id"] == "fx_resolved_12" and e["disposition"]["by"] == "SE" for e in sess["footingExceptions"])
