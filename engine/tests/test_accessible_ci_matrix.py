"""CI acceptance matrix for accessible PDF/UA-1 binder exports (AC-1, AC-2, AC-3)."""

from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import shutil

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import (
    AccessibleExportRefusal,
    validate_accessible_file,
)
from workpaper_engine.binder import export_binder

REPO_DIR = Path(__file__).resolve().parents[2]
LIBERATION_TTF = REPO_DIR / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"
FONT_NAME = "LibSansA11yMatrix"
PINNED_VERAPDF_SHA = "d1693a5f0bf0997180f6d97e8a5568b0cf39e27eee338d439c8adb58435c1e89"


def _verapdf_required() -> bool:
    # The Linux and macOS accessibility step sets this after installing veraPDF. The general engine
    # run comes before that step, and Windows has no veraPDF, so CI alone does not require it.
    return os.environ.get("WPT_REQUIRE_VERAPDF", "").lower() in ("1", "true")


def _assert_accessible_gate(val: dict) -> None:
    """Assert structural validation and enforce veraPDF presence when CI / WPT_REQUIRE_VERAPDF=1."""
    assert val["structuralValidation"]["passed"] is True, val["structuralValidation"]
    ind = val["independentValidator"]
    if _verapdf_required():
        if ind.get("status") != "RAN":
            raise AssertionError(
                f"veraPDF is required in CI (WPT_REQUIRE_VERAPDF=1) but status was {ind.get('status')!r}: {ind}"
            )
        assert ind.get("passed") is True, ind
        assert val.get("verifiedCompliant") is True, val
    elif ind.get("status") == "RAN":
        assert ind.get("passed") is True, ind
        assert val.get("verifiedCompliant") is True, val
    else:
        assert val.get("verifiedCompliant") is False


def _register_font() -> str:
    if FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_NAME, str(LIBERATION_TTF)))
    return FONT_NAME


def _make_embedded_text_pdf(path: Path, heading: str = "Lead Sheet A-1", body: str = "Prepared for FY2026 review.") -> None:
    fn = _register_font()
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=fn, initialFontSize=11)
    c.setTitle(heading)
    c.setFont(fn, 14)
    c.drawString(72, 740, heading)
    c.setFont(fn, 11)
    c.drawString(72, 712, body)
    c.save()


def _make_table_pdf(path: Path) -> None:
    fn = _register_font()
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=fn, initialFontSize=11)
    c.setTitle("Trial Balance Table")
    c.setFont(fn, 14)
    c.drawString(72, 740, "Trial Balance")
    c.setFont(fn, 11)
    c.drawString(72, 712, "Account")
    c.drawString(240, 712, "Current Year")
    c.drawString(390, 712, "Prior Year")
    c.drawString(72, 690, "Cash")
    c.drawString(240, 690, "$12,345.00")
    c.drawString(390, 690, "$10,000.00")
    c.save()


def _make_note_pdf(path: Path) -> None:
    base = path.with_suffix(".base.pdf")
    _make_embedded_text_pdf(base, heading="Notes Page", body="Cash balance tied to bank confirmation.")
    with pikepdf.open(base) as pdf:
        popup = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Popup"),
            Rect=Array([200, 620, 380, 720]),
            Open=False,
        ))
        note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([150, 700, 174, 724]),
            Contents="Verify cash total against statement",
            T="Reviewer",
            F=4,
            Popup=popup,
            Name=Name("/Note"),
        ))
        popup[Name("/Parent")] = note
        pdf.pages[0].obj[Name("/Annots")] = Array([note, popup])
        pdf.save(path)
    base.unlink(missing_ok=True)


def _make_scanned_pdf(path: Path) -> None:
    img_buf = BytesIO()
    Image.new("RGB", (100, 100), (240, 240, 240)).save(img_buf, format="JPEG")
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        im = Stream(pdf, img_buf.getvalue())
        im[Name("/Type")] = Name("/XObject")
        im[Name("/Subtype")] = Name("/Image")
        im[Name("/Width")] = 100
        im[Name("/Height")] = 100
        im[Name("/ColorSpace")] = Name("/DeviceRGB")
        im[Name("/BitsPerComponent")] = 8
        im[Name("/Filter")] = Name("/DCTDecode")
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(Im0=pdf.make_indirect(im)))
        page.obj[Name("/Contents")] = Stream(pdf, b"q 200 0 0 200 72 500 cm /Im0 Do Q")
        pdf.save(path)


def _make_unembedded_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Standard-14 Helvetica unembedded text")
    c.save()


def test_ac1_ci_wires_pinned_verapdf_and_fails_when_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    installer = (REPO_DIR / "tools" / "ci" / "install-verapdf.sh").read_text(encoding="utf-8")
    assert PINNED_VERAPDF_SHA in installer
    assert 'VERAPDF_VERSION="1.28.2"' in installer
    assert "verapdf-greenfield-${VERAPDF_VERSION}-installer.zip" in installer
    assert "sha256sum" in installer and "shasum -a 256" in installer

    linux_yml = (REPO_DIR / ".github" / "workflows" / "linux.yml").read_text(encoding="utf-8")
    macos_yml = (REPO_DIR / ".github" / "workflows" / "macos.yml").read_text(encoding="utf-8")
    for name, text in (("linux.yml", linux_yml), ("macos.yml", macos_yml)):
        assert "tools/ci/install-verapdf.sh" in text, f"{name} missing install-verapdf.sh"
        assert "WPT_REQUIRE_VERAPDF" in text, f"{name} missing WPT_REQUIRE_VERAPDF"
        assert "test_accessible_ci_matrix.py" in text, f"{name} missing test_accessible_ci_matrix.py"
        assert "verify:desktop-keyboard" in text, f"{name} missing verify:desktop-keyboard"
        assert "verify:desktop-accessible-export" in text, f"{name} missing verify:desktop-accessible-export"

    pkg = json.loads((REPO_DIR / "app" / "package.json").read_text(encoding="utf-8"))
    assert "verify:desktop-keyboard" in pkg["scripts"]
    assert "verify:desktop-accessible-export" in pkg["scripts"]

    # Prove missing veraPDF fails the CI gate instead of skipping
    src = tmp_path / "src.pdf"
    out = tmp_path / "out.pdf"
    _make_embedded_text_pdf(src)
    export_binder({
        "sources": {"A": str(src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "CI Gate Test", "lang": "en-US"},
        "output": str(out),
    })
    monkeypatch.setenv("WPT_REQUIRE_VERAPDF", "1")
    monkeypatch.delenv("VERAPDF_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    val = validate_accessible_file({"path": str(out)})
    with pytest.raises(AssertionError, match="veraPDF"):
        _assert_accessible_gate(val)


def test_ac2_supported_binder_matrix_text_tables_notes_and_imported_pages(tmp_path: Path):
    # 1. Text + headings
    text_src = tmp_path / "text.pdf"
    text_out = tmp_path / "text_ua.pdf"
    _make_embedded_text_pdf(text_src, heading="Lead Sheet A-1", body="Prepared for FY2026 audit.")
    export_binder({
        "sources": {"A": str(text_src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [{"title": "Lead Sheet A-1", "page": "p1"}],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {
            "title": "Text Workpaper",
            "lang": "en-US",
            "headings": [{"level": 1, "text": "Lead Sheet A-1", "pageIndex": 0}],
        },
        "output": str(text_out),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(text_out)}))

    # 2. Tables with caption & column headers
    tbl_src = tmp_path / "table.pdf"
    tbl_out = tmp_path / "table_ua.pdf"
    _make_table_pdf(tbl_src)
    export_binder({
        "sources": {"A": str(tbl_src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {
            "title": "Table Workpaper",
            "lang": "en-US",
            "tables": [{
                "pageIndex": 0,
                "caption": "Trial Balance",
                "headers": ["Account", "Current Year", "Prior Year"],
                "rows": [["Cash", "$12,345.00", "$10,000.00"]],
            }],
        },
        "output": str(tbl_out),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(tbl_out)}))

    # 3. Native sticky note (/Text + reciprocal /Popup)
    note_src = tmp_path / "note.pdf"
    note_out = tmp_path / "note_ua.pdf"
    _make_note_pdf(note_src)
    export_binder({
        "sources": {"A": str(note_src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Notes Workpaper", "lang": "en-US"},
        "output": str(note_out),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(note_out)}))

    # 4a. Multi-source imported embedded-font pages
    imp_b = tmp_path / "imported_b.pdf"
    imp_out = tmp_path / "imported_ua.pdf"
    _make_embedded_text_pdf(imp_b, heading="Lead Sheet B-1", body="Imported supporting schedule.")
    export_binder({
        "sources": {"A": str(text_src), "B": str(imp_b)},
        "pages": [
            {"id": "p1", "source": "A", "index": 0},
            {"id": "p2", "source": "B", "index": 0},
        ],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Multi-Source Imported Binder", "lang": "en-US"},
        "output": str(imp_out),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(imp_out)}))

    # 4b. Already-tagged imported page preserved through accessible_structure_copy
    reexport_out = tmp_path / "reexport_tagged_ua.pdf"
    export_binder({
        "sources": {"T": str(text_out)},
        "pages": [{"id": "p1", "source": "T", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Preserved Tagged Import", "lang": "en-US"},
        "output": str(reexport_out),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(reexport_out)}))


def test_ac2_refused_content_reports_actionable_messages_and_writes_no_output(tmp_path: Path):
    emb = tmp_path / "emb.pdf"
    _make_embedded_text_pdf(emb)
    scan = tmp_path / "scan.pdf"
    _make_scanned_pdf(scan)
    unemb = tmp_path / "unemb.pdf"
    _make_unembedded_pdf(unemb)

    # Create a real tagged page for mixed tagged/untagged refusal
    tagged = tmp_path / "tagged.pdf"
    export_binder({
        "sources": {"A": str(emb)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Tagged Page", "lang": "en-US"},
        "output": str(tagged),
    })

    cases = [
        (
            "tick_flattened",
            {
                "sources": {"A": str(emb)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [{"id": "t1", "page": "p1", "kind": "tick", "symbol": "F", "nx": 0.2, "ny": 0.2, "nw": 0.05, "nh": 0.03}],
                "links": [], "bookmarks": [], "flatten": True, "accessible": True,
                "accessible_meta": {"title": "Tick Flat", "lang": "en-US"},
            },
            "PDFUA_UNSUPPORTED_CONTENT",
        ),
        (
            "tick_annotation",
            {
                "sources": {"A": str(emb)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [{"id": "t1", "page": "p1", "kind": "tick", "symbol": "F", "nx": 0.2, "ny": 0.2, "nw": 0.05, "nh": 0.03}],
                "links": [], "bookmarks": [], "flatten": False, "accessible": True,
                "accessible_meta": {"title": "Tick Annot", "lang": "en-US"},
            },
            "PDFUA_UNTAGGED_ANNOTATIONS",
        ),
        (
            "tape_flattened",
            {
                "sources": {"A": str(emb)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [{"id": "tp1", "page": "p1", "kind": "tape", "nx": 0.2, "ny": 0.3, "nw": 0.2, "nh": 0.1, "lines": ["10.00", "+ 20.00", "= 30.00"]}],
                "links": [], "bookmarks": [], "flatten": True, "accessible": True,
                "accessible_meta": {"title": "Tape Flat", "lang": "en-US"},
            },
            "PDFUA_UNEMBEDDED_FONT",
        ),
        (
            "tape_annotation",
            {
                "sources": {"A": str(emb)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [{"id": "tp1", "page": "p1", "kind": "tape", "nx": 0.2, "ny": 0.3, "nw": 0.2, "nh": 0.1, "lines": ["10.00", "+ 20.00", "= 30.00"]}],
                "links": [], "bookmarks": [], "flatten": False, "accessible": True,
                "accessible_meta": {"title": "Tape Annot", "lang": "en-US"},
            },
            "PDFUA_UNEMBEDDED_FONT",
        ),
        (
            "scanned_page",
            {
                "sources": {"A": str(scan)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [], "links": [], "bookmarks": [], "flatten": True, "accessible": True,
                "accessible_meta": {"title": "Scan", "lang": "en-US"},
            },
            "PDFUA_UNSUPPORTED_CONTENT",
        ),
        (
            "unembedded_font",
            {
                "sources": {"A": str(unemb)},
                "pages": [{"id": "p1", "source": "A", "index": 0}],
                "annotations": [], "links": [], "bookmarks": [], "flatten": True, "accessible": True,
                "accessible_meta": {"title": "Unembedded", "lang": "en-US"},
            },
            "PDFUA_UNEMBEDDED_FONT",
        ),
        (
            "mixed_tagged_untagged",
            {
                "sources": {"T": str(tagged), "U": str(emb)},
                "pages": [
                    {"id": "p1", "source": "T", "index": 0},
                    {"id": "p2", "source": "U", "index": 0},
                ],
                "annotations": [], "links": [], "bookmarks": [], "flatten": True, "accessible": True,
                "accessible_meta": {"title": "Mixed", "lang": "en-US"},
            },
            "PDFUA_UNSUPPORTED_SOURCE_STRUCTURE",
        ),
    ]

    for label, spec, expected_code in cases:
        out = tmp_path / f"refused_{label}.pdf"
        spec["output"] = str(out)
        with pytest.raises(AccessibleExportRefusal, match=expected_code):
            export_binder(spec)
        assert not out.exists(), f"{label} unexpectedly wrote output PDF"


def test_ac3_negative_controls_fail_on_removed_tag_language_or_title(tmp_path: Path):
    src = tmp_path / "src.pdf"
    good = tmp_path / "good.pdf"
    _make_embedded_text_pdf(src, heading="Lead Sheet A-1", body="All content tagged cleanly.")
    export_binder({
        "sources": {"A": str(src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {
            "title": "Negative Control Binder",
            "lang": "en-US",
            "headings": [{"level": 1, "text": "Lead Sheet A-1", "pageIndex": 0}],
        },
        "output": str(good),
    })
    _assert_accessible_gate(validate_accessible_file({"path": str(good)}))

    # 1a. Remove entire /StructTreeRoot
    no_tree = tmp_path / "no_struct_tree.pdf"
    with pikepdf.open(good) as pdf:
        del pdf.Root["/StructTreeRoot"]
        pdf.save(no_tree)
    v_tree = validate_accessible_file({"path": str(no_tree)})
    assert v_tree["structuralValidation"]["passed"] is False
    assert v_tree["verifiedCompliant"] is False
    if v_tree["independentValidator"].get("status") == "RAN":
        assert v_tree["independentValidator"]["passed"] is False

    # 1b. Remove one /MCID child from structure tree so a text run is untagged
    dropped_mcid = tmp_path / "dropped_mcid.pdf"
    with pikepdf.open(good) as pdf:
        sect = pdf.Root["/StructTreeRoot"]["/K"][0]["/K"][0]
        kids = list(sect["/K"])
        assert len(kids) >= 2
        sect[Name("/K")] = Array(kids[:-1])
        pdf.save(dropped_mcid)
    v_mcid = validate_accessible_file({"path": str(dropped_mcid)})
    assert v_mcid["structuralValidation"]["passed"] is False
    assert v_mcid["verifiedCompliant"] is False

    # 2. Remove /Lang
    no_lang = tmp_path / "no_lang.pdf"
    with pikepdf.open(good) as pdf:
        del pdf.Root["/Lang"]
        pdf.save(no_lang)
    v_lang = validate_accessible_file({"path": str(no_lang)})
    assert v_lang["structuralValidation"]["passed"] is False
    assert v_lang["verifiedCompliant"] is False
    if v_lang["independentValidator"].get("status") == "RAN":
        assert v_lang["independentValidator"]["passed"] is False

    # 3. Remove /Title and XMP dc:title
    no_title = tmp_path / "no_title.pdf"
    with pikepdf.open(good) as pdf:
        if "/Title" in pdf.docinfo:
            del pdf.docinfo["/Title"]
        meta = pdf.Root.get("/Metadata")
        if isinstance(meta, Stream):
            xmp = bytes(meta.read_bytes()).decode("utf-8", errors="replace")
            import re
            xmp = re.sub(r"<dc:title>.*?</dc:title>", "", xmp, flags=re.S)
            new_meta = Stream(pdf, xmp.encode("utf-8"))
            new_meta[Name("/Type")] = Name("/Metadata")
            new_meta[Name("/Subtype")] = Name("/XML")
            pdf.Root[Name("/Metadata")] = pdf.make_indirect(new_meta)
        pdf.save(no_title)
    v_title = validate_accessible_file({"path": str(no_title)})
    assert v_title["structuralValidation"]["passed"] is False
    assert v_title["verifiedCompliant"] is False
    if v_title["independentValidator"].get("status") == "RAN":
        assert v_title["independentValidator"]["passed"] is False
