"""A corrected table exports exactly as shown, and a batch run writes only where it was told to."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine import cli
from workpaper_engine.document_intelligence import DocumentIntelligenceError, corrected_table
from workpaper_engine.document_intelligence.corrected_table import parse_corrected_table, read_figure
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter


def _make_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 10)
    y = 700
    for label, amount in (("Account", "2024"), ("Cash", "$12,400.00"), ("Receivables", "$8,175.00"), ("Total", "$20,575.00")):
        c.drawString(72, y, label)
        c.drawRightString(420, y, amount)
        c.line(72, y - 4, 430, y - 4)
        y -= 20
    c.showPage()
    c.save()
    return path


def _export(tmp_path: Path, table: dict, *, out_name: str = "table.xlsx") -> tuple[dict, Path]:
    source = tmp_path / "source.pdf"
    if not source.exists():
        _make_pdf(source)
    out = tmp_path / out_name
    adapter = SecureMcpAdapter([], approved_files=[source], approved_outputs=[out], state_dir=tmp_path / "state")
    args = {"path": str(source), "output_path": str(out), "corrected_table": table}
    preview = adapter.invoke("document_export_excel", {**args, "preview_only": True})
    if not preview["ok"]:
        return preview, out
    assert not out.exists(), "a preview must not write"
    return adapter.invoke("document_export_excel", {**args, "confirm_token": preview["result"]["confirmToken"]}), out


def test_the_workbook_holds_exactly_the_corrected_table(tmp_path: Path) -> None:
    matrix = [
        ["Account", "Number", "2024", "Rate", "Note"],
        ["Cash", "00123", "99,999.00", "7.25%", "=1+1"],
        ["Receivables", "0045-9", "(1,200.50)", "", "+plus"],
        ["Loan", "7", "-$500.00", "(2.5%)", "@name"],
        ["Total", "", "98,298.50", "", "- see note"],
    ]
    result, out = _export(tmp_path, {
        "matrix": matrix, "header_row_count": 1, "subtotal_rows": [4], "column_periods": {"2": "FY 2024"}, "page_index": 0,
    })
    assert result["ok"] is True, result
    wb = openpyxl.load_workbook(out)
    ws = wb[corrected_table.TABLE_SHEET]
    assert (ws.max_row, ws.max_column) == (5, 5)

    # Figures are numbers with the right sign, and show the way they were typed.
    assert ws["C2"].value == 99999 and ws["C2"].number_format.startswith("#,##0.00")
    assert ws["C3"].value == pytest.approx(-1200.5) and "(" in ws["C3"].number_format
    assert ws["C4"].value == -500 and "$" in ws["C4"].number_format
    assert ws["D2"].value == pytest.approx(0.0725) and "0.00%" in ws["D2"].number_format
    assert ws["D4"].value == pytest.approx(-0.025)
    # Everything else is the exact text shown. A header year stays a label.
    assert ws["C1"].value == "2024"
    for ref in ("A1", "A2", "B2", "B3", "E2", "E3", "E4", "E5"):
        cell = ws[ref]
        assert cell.value == matrix[cell.row - 1][cell.column - 1]
        assert cell.data_type == "s", ref
    for ref in ("E2", "E3", "E4", "E5"):
        assert ws[ref].quotePrefix, "a formula-like cell must stay text even after it is edited"
    assert ws["D3"].value is None and ws["B5"].value is None

    notes = {row[0].value: row[1].value for row in wb[corrected_table.NOTES_SHEET].iter_rows()}
    assert notes["Status"] == "Corrected by a person"
    assert notes["Source PDF"] == "source.pdf"
    assert notes["Period, column C"] == "FY 2024"


def test_an_unchanged_table_is_not_called_corrected(tmp_path: Path) -> None:
    source = _make_pdf(tmp_path / "source.pdf")
    adapter = SecureMcpAdapter([], approved_files=[source], state_dir=tmp_path / "state")
    found = adapter.invoke("document_tables_extract", {"path": str(source)})["result"]["tables"]["items"][0]
    result, out = _export(tmp_path, {"matrix": found["matrix"], "header_row_count": 1})
    assert result["ok"] is True, result
    assert openpyxl.load_workbook(out)[corrected_table.NOTES_SHEET]["B1"].value == "Not corrected"

    changed = [list(row) for row in found["matrix"]]
    changed[1][1] = "$12,400.01"
    result, out = _export(tmp_path, {"matrix": changed, "header_row_count": 1}, out_name="changed.xlsx")
    assert result["ok"] is True, result
    book = openpyxl.load_workbook(out)
    assert book[corrected_table.NOTES_SHEET]["B1"].value == "Corrected by a person"
    assert book[corrected_table.TABLE_SHEET]["B2"].value == pytest.approx(12400.01)


@pytest.mark.parametrize("text,expected", [
    ("99,999.00", "99999"), ("(1,200.50)", "-1200.50"), ("$(5.00)", "-5"), ("($5.00)", "-5"), ("-5", "-5"),
    ("\u22125.25", "-5.25"), ("5.25-", "-5.25"), (".50", "0.5"), ("0", "0"), ("0.00", "0"), ("7.25%", "0.0725"),
    ("(7.25%)", "-0.0725"), ("(7.25)%", "-0.0725"), ("$ 1,234", "1234"), ("999999999999999", "999999999999999"),
])
def test_typed_figures_become_numbers(text: str, expected: str) -> None:
    figure = read_figure(text)
    assert figure is not None and figure[0] == Decimal(expected)


@pytest.mark.parametrize("text", [
    "", "-", "--5", "(5", "5)", "(-5)", "007", "00123", "1,23", "12,34.00", "1.234,56", "12/31/2024", "100 CR", "=5",
    "+5", "$", "%", "()", "5%%", "$5%", "1e5", "1000000000000000", "12 34", "555-1234",
])
def test_anything_unclear_stays_text(text: str) -> None:
    assert read_figure(text) is None


@pytest.mark.parametrize("table", [
    None, [], {}, {"matrix": []}, {"matrix": [[]]}, {"matrix": [["a", "b"], ["c"]]}, {"matrix": [["a", 5]]},
    {"matrix": [["a"]], "header_row_count": 2}, {"matrix": [["a"]], "header_row_count": True},
    {"matrix": [["a"]], "subtotal_rows": [1]}, {"matrix": [["a"]], "column_periods": {"1": "x"}},
    {"matrix": [["a"]], "page_index": -1}, {"matrix": [["x" * (corrected_table.MAX_CELL_CHARS + 1)]]},
    {"matrix": [["a"]] * (corrected_table.MAX_ROWS + 1)}, {"matrix": [["a"] * (corrected_table.MAX_COLS + 1)]},
    {"matrix": [["a"] * 200] * 1001},
])
def test_a_bad_table_is_refused(table: object) -> None:
    with pytest.raises(DocumentIntelligenceError) as refused:
        parse_corrected_table(table)
    assert refused.value.code == "CORRECTED_TABLE_INVALID"


def test_a_bad_table_is_refused_at_preview_and_a_changed_one_at_confirm(tmp_path: Path) -> None:
    refused, out = _export(tmp_path, {"matrix": [["a", "b"], ["c"]]})
    assert refused["error"]["code"] == "CORRECTED_TABLE_INVALID"
    assert not out.exists()

    source = tmp_path / "source.pdf"
    adapter = SecureMcpAdapter([], approved_files=[source], approved_outputs=[out], state_dir=tmp_path / "state")
    args = {"path": str(source), "output_path": str(out)}
    preview = adapter.invoke("document_export_excel", {**args, "corrected_table": {"matrix": [["1"]]}, "preview_only": True})
    changed = adapter.invoke("document_export_excel", {
        **args, "corrected_table": {"matrix": [["2"]]}, "confirm_token": preview["result"]["confirmToken"],
    })
    assert changed["error"]["code"] == "CONFIRM_CONFIG_MISMATCH"
    assert not out.exists()


def _files(folder: Path) -> set[str]:
    return {str(p.relative_to(folder)) for p in folder.rglob("*")}


def test_batch_needs_a_named_folder_and_keeps_state_out_of_approved_folders(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    approved.mkdir()
    source = _make_pdf(approved / "source.pdf")
    before = _files(approved)

    # No state folder and no output folder named: nothing lands beside the client's files.
    adapter = SecureMcpAdapter([approved])
    for extra in ({}, {"output_dir": ""}, {"output_dir": "  "}):
        refused = adapter.invoke("document_batch_submit", {"paths": [str(source)], **extra})
        assert refused["error"]["code"] == "OUTPUT_FOLDER_REQUIRED"
    assert _files(approved) == before
    assert approved not in adapter.state_dir.parents

    outside = adapter.invoke("document_batch_submit", {"paths": [str(source)], "output_dir": str(tmp_path / "elsewhere")})
    assert outside["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"
    assert not (tmp_path / "elsewhere").exists()

    # A call that already names an approved folder still works.
    done = adapter.invoke("document_batch_submit", {"paths": [str(source)], "output_dir": str(approved / "out")})
    assert done["ok"] is True, done
    assert (approved / "out/accounting_pipeline_summary.json").exists()
    assert not (approved / ".docintel_state").exists()
    # The working file named every source, so it goes when the job ends.
    assert not list(adapter.state_dir.glob("batch_*"))

    # A second run never replaces what the first one wrote, which may have been edited since.
    edited = approved / "out/accounting_pipeline_summary.json"
    edited.write_text("edited by a person", encoding="utf-8")
    again = adapter.invoke("document_batch_submit", {"paths": [str(source)], "output_dir": str(approved / "out")})
    assert again["error"]["code"] == "OUTPUT_FOLDER_NOT_EMPTY"
    assert edited.read_text(encoding="utf-8") == "edited by a person"


def test_an_export_never_replaces_a_pdf_with_another_kind_of_file(tmp_path: Path) -> None:
    source, other = _make_pdf(tmp_path / "Statement.pdf"), _make_pdf(tmp_path / "Other.pdf")
    before = other.read_bytes(), source.read_bytes()
    adapter = SecureMcpAdapter([tmp_path], state_dir=tmp_path / "state")
    names = ["Other.pdf"] + (["statement.PDF"] if (tmp_path / "statement.PDF").exists() else [])
    for name in names:
        refused = adapter.invoke("document_export_universal", {
            "path": str(source), "output_path": str(tmp_path / name), "format": "txt", "overwrite": True, "preview_only": True})
        assert refused["error"]["code"] == "ORIGINAL_DOCUMENT_PRESERVATION", refused
    assert (other.read_bytes(), source.read_bytes()) == before


def test_a_picked_batch_folder_allows_writing_there_and_nothing_else(tmp_path: Path) -> None:
    client = tmp_path / "client"
    client.mkdir()
    source = _make_pdf(client / "source.pdf")
    picked = tmp_path / "picked" / "LedgerPDF batch"
    picked.parent.mkdir()
    secret = _make_pdf(picked.parent / "other client.pdf")

    def run(tool: str, args: dict) -> dict:
        return cli.handle({
            "cmd": "docintel_invoke", "tool": tool, "args": args, "approved_roots": [], "approved_files": [str(source)],
            "approved_output_folders": [str(picked)], "state_dir": str(tmp_path / "state"),
        })["result"]

    beside = run("document_batch_submit", {"paths": [str(source)], "output_dir": str(picked.parent / "beside")})
    assert beside["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"
    climbing = run("document_batch_submit", {"paths": [str(source)], "output_dir": str(picked / ".." / "beside")})
    assert climbing["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"
    assert run("document_analyze", {"path": str(secret)})["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"

    done = run("document_batch_submit", {"paths": [str(source)], "output_dir": str(picked)})
    assert done["ok"] is True, done
    assert json.loads((picked / "accounting_pipeline_summary.json").read_text(encoding="utf-8"))
    assert len(list((picked / "excel").glob("*.xlsx"))) == 1
    assert _files(client) == {"source.pdf"}
    assert _files(picked.parent) - {"other client.pdf"} == {
        str(p.relative_to(picked.parent)) for p in [picked, *picked.rglob("*")]
    }
