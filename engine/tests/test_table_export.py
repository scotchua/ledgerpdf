import hashlib
import io
import os
import tempfile

import openpyxl
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.table_export import table_export, TableExportRefusal


def _make_pdf() -> bytes:
    """Return the bytes of a simple 3-column table PDF."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 12)
    # Header
    c.drawString(50, 700, "Account")
    c.drawString(200, 700, "2025")
    c.drawString(350, 700, "2026")
    # Row 1
    c.drawString(50, 680, "Cash")
    c.drawString(200, 680, "1,250.00")
    c.drawString(350, 680, "(300.00)")
    # Row 2
    c.drawString(50, 660, "Receivables")
    c.drawString(200, 660, "$4,000")
    c.drawString(350, 660, "12.5%")
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture
def pdf_bytes():
    return _make_pdf()


def test_whole_page_export(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    result = table_export({
        "path": str(src),
        "page": 1,
        "output_path": str(out),
    })
    assert result["page"] == 1
    assert result["rows"] == 3
    assert result["columns"] == 3
    assert result["numeric_cells"] == 4  # 1,250.00, (300.00), $4,000, 12.5%
    assert result["output_path"] == str(out)
    assert result["source_sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert out.exists()
    assert result["output_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()

    wb = openpyxl.load_workbook(out)
    ws = wb["Table"]
    # Header row
    assert ws.cell(1, 1).value == "Account"
    assert ws.cell(1, 2).value == "2025"
    assert ws.cell(1, 3).value == "2026"
    # Row 1
    assert ws.cell(2, 1).value == "Cash"
    assert ws.cell(2, 2).value == 1250.0
    assert ws.cell(2, 2).number_format == '#,##0.00;(#,##0.00)'
    assert ws.cell(2, 3).value == -300.0
    assert ws.cell(2, 3).number_format == '#,##0.00;(#,##0.00)'
    # Row 2
    assert ws.cell(3, 1).value == "Receivables"
    assert ws.cell(3, 2).value == 4000.0
    assert ws.cell(3, 3).value == 0.125
    assert ws.cell(3, 3).number_format == '0.00%'


def test_rect_limits_export(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out_rect.xlsx"
    # Normalised display coords run from the top: page 612x792, baseline
    # y=700 is about 0.116 from the top, y=680 about 0.141, y=660 about 0.167.
    # x=50->0.0817, x=200->0.3268, x=350->0.5719
    # Rect that keeps the first two columns and the top two rows only.
    result = table_export({
        "path": str(src),
        "page": 1,
        "rect": [0.05, 0.09, 0.50, 0.145],
        "output_path": str(out),
    })
    assert result["rows"] == 2
    assert result["columns"] == 2
    wb = openpyxl.load_workbook(out)
    ws = wb["Table"]
    assert ws.cell(1, 1).value == "Account"
    assert ws.cell(1, 2).value == "2025"
    assert ws.cell(2, 1).value == "Cash"
    assert ws.cell(2, 2).value == 1250.0


def test_blank_page_no_text(tmp_path):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.showPage()
    c.save()
    src = tmp_path / "blank.pdf"
    src.write_bytes(buf.getvalue())
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "NO_TEXT"


def test_bad_page_number(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 2, "output_path": str(out)})
    assert exc.value.code == "UNSUPPORTED_PDF"


def test_bad_rect(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "rect": [0, 0, 2, 1], "output_path": str(out)})
    assert exc.value.code == "UNSUPPORTED_PDF"


def test_output_exists(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    out.write_text("existing")
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "OUTPUT_EXISTS"
    # File must be untouched
    assert out.read_text() == "existing"


def test_non_xlsx_output(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.txt"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "WRITE_FAILED"


def test_source_unchanged(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert src.read_bytes() == pdf_bytes
