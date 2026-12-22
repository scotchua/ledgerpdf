"""Round-3 repair tests covering RF-9, RF-16, and RF-20 (exact brief cases)."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import openpyxl
import pikepdf
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine import binder as binder_mod
from workpaper_engine import session_store
from workpaper_engine.revision.alignment import align_documents
from workpaper_engine.revision.descriptors import index_document
from workpaper_engine.revision.financial import compare_financial_schedules
from workpaper_engine.revision.reports import export_revision_reports, preview_report_summary
from workpaper_engine.revision.rollforward import apply_rollforward, preview_rollforward

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "app"


def _sha(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _parse_session_check(session_obj: dict, **expects) -> dict:
    out_cjs = APP_DIR / "out" / "verify-revision-parse-session.cjs"
    if not out_cjs.is_file():
        esbuild_bin = APP_DIR / "node_modules" / ".bin" / ("esbuild.cmd" if os.name == "nt" else "esbuild")
        subprocess.run(
            [str(esbuild_bin), str(APP_DIR / "scripts" / "verify-revision-parse-session.ts"),
             "--bundle", "--platform=node", "--format=cjs", f"--outfile={out_cjs}", "--log-level=warning"],
            check=True, cwd=str(APP_DIR),
        )
    proc = subprocess.run(
        ["node", str(out_cjs)],
        input=json.dumps({"session": session_obj, **expects}),
        text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, f"parseSession failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def _make_text_pdf(path: Path, pages_lines: list[list[str]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for lines in pages_lines:
        y = 720
        for ln in lines:
            c.drawString(54, y, ln)
            y -= 18
        c.showPage()
    c.save()


@pytest.mark.parametrize("before_line,after_line", [
    ("December 31, 2025", "December 31, 2026"),
    ("As of December 31, 2025", "As of December 31, 2026"),
    ("For the year ended December 31, 2025", "For the year ended December 31, 2026"),
    ("December 31, 2025 and 2024", "December 31, 2026 and 2025"),
    ("2025 2024", "2026 2025"),
    ("12/31/2025", "12/31/2026"),
])
def test_rf9_dates_and_year_only_rows_produce_no_finding(before_line: str, after_line: str):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["findings"] == [], f"Unexpected confirmed finding for {before_line!r} -> {after_line!r}: {res['findings']}"
    assert res["changedCount"] == 0
    assert res.get("flaggedYearChecks", []) == [], f"Unexpected flagged check for {before_line!r} -> {after_line!r}"
    assert res.get("flaggedYearCount", 0) == 0


@pytest.mark.parametrize("before_line,after_line,expected_label,expected_before,expected_after", [
    ("Supplies 2000", "Supplies 2050", "Supplies", "2000", "2050"),
    ("Audit fees 2000", "Audit fees 2050", "Audit fees", "2000", "2050"),
    ("Schedule fees 1950", "Schedule fees 2050", "Schedule fees", "1950", "2050"),
    ("May rent 2000", "May rent 2050", "May rent", "2000", "2050"),
    ("Supplies 2000 2010", "Supplies 2050 2010", "Supplies", "2000", "2050"),
])
def test_rf9_bare_numbers_1900_2099_flagged_not_confirmed(
    before_line: str, after_line: str, expected_label: str, expected_before: str, expected_after: str,
):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["findings"] == [], f"Must NOT be confirmed finding: {res['findings']}"
    assert res["changedCount"] == 0
    flagged = res.get("flaggedYearChecks", [])
    assert res.get("flaggedYearCount", 0) == 1
    assert len(flagged) == 1
    item = flagged[0]
    assert item["message"] == "may be a year, check"
    assert item["label"] == expected_label
    assert item["beforeValue"]["rawText"] == expected_before
    assert item["afterValue"]["rawText"] == expected_after


def test_rf9_tax_year_never_confirmed():
    res = compare_financial_schedules(["Tax year 2025"], ["Tax year 2026"])
    assert res["findings"] == []
    assert res["changedCount"] == 0


@pytest.mark.parametrize("before_line,after_line,expected_label,expected_delta_cents", [
    ("Supplies $2000", "Supplies $2050", "Supplies", 5000),
    ("Report preparation 1,950", "Report preparation 2,050", "Report preparation", 10000),
    ("Balance December 31, 2025 1,234.56", "Balance December 31, 2025 9,234.56", "Balance", 800000),
    ("Cash.......1,234.56", "Cash.......9,234.56", "Cash", 800000),
    ("Total was 1,234.56.", "Total was 9,234.56.", "Total was", 800000),
])
def test_rf9_confirmed_amounts_exact_delta_no_flagged(
    before_line: str, after_line: str, expected_label: str, expected_delta_cents: int,
):
    res = compare_financial_schedules([before_line], [after_line])
    assert res.get("flaggedYearChecks", []) == []
    assert res.get("flaggedYearCount", 0) == 0
    assert res["changedCount"] == 1
    assert len(res["findings"]) == 1
    f = res["findings"][0]
    assert f["label"] == expected_label
    assert f["deltaCents"] == expected_delta_cents


def test_rf9_reports_show_flagged_year_checks_separately(tmp_path: Path):
    alignment = {
        "beforeSha256": "a" * 64,
        "afterSha256": "b" * 64,
        "beforePageCount": 2,
        "afterPageCount": 2,
        "mappings": [
            {"beforePage": 0, "afterPage": 0, "beforeLabel": "1", "afterLabel": "1", "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high"},
            {"beforePage": 1, "afterPage": 1, "beforeLabel": "2", "afterLabel": "2", "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high"},
        ],
        "groups": [],
        "added": [],
        "removed": [],
        "unresolved": [],
    }
    fin_res = compare_financial_schedules(
        ["Supplies 2000", "Cash 1,000.00"],
        ["Supplies 2050", "Cash 1,500.00"],
    )
    prev = preview_report_summary(
        alignment,
        financial_findings=fin_res["findings"],
        flagged_year_checks=fin_res["flaggedYearChecks"],
        compared_pairs=["0:0", "1:1"],
    )
    assert prev["counts"]["financialFindings"] == 1
    assert prev["counts"]["flaggedYearChecks"] == 1
    assert "Possible Year / Ambiguous Number Checks" in prev["sections"]

    out = export_revision_reports(
        alignment,
        output_dir=tmp_path,
        stem="rf9-report",
        financial_findings=fin_res["findings"],
        flagged_year_checks=fin_res["flaggedYearChecks"],
        compared_pairs=["0:0", "1:1"],
    )
    assert out["reconciled"] is True
    assert out["counts"]["flaggedYearChecks"] == 1
    assert out["writtenCounts"]["pdf"]["flaggedYearChecks"] == 1
    assert out["writtenCounts"]["xlsx"]["flaggedYearChecks"] == 1

    payload = json.loads(Path(out["json"]["path"]).read_text(encoding="utf-8"))
    assert len(payload["flaggedYearChecks"]) == 1
    assert payload["flaggedYearChecks"][0]["message"] == "may be a year, check"
    assert len(payload["financialFindings"]) == 1

    wb = openpyxl.load_workbook(out["xlsx"]["path"], read_only=True)
    assert "FlaggedYearChecks" in wb.sheetnames
    rows = list(wb["FlaggedYearChecks"].iter_rows(min_row=2, values_only=True))
    wb.close()
    assert len(rows) == 1
    assert "may be a year, check" in str(rows[0])

    pdf_txt = subprocess.run(["pdftotext", out["pdf"]["path"], "-"], capture_output=True, text=True, check=True).stdout
    assert "Possible Year / Ambiguous Number Checks (1)" in pdf_txt
    assert "may be a year, check" in pdf_txt
    assert "2000" in pdf_txt and "2050" in pdf_txt


def test_rf16_reftarget_remaps_to_itemless_matched_page_and_exception_links_disclosed(tmp_path: Path):
    before = tmp_path / "b.pdf"
    after = tmp_path / "a.pdf"
    binder_p = tmp_path / "bnd.pdf"
    out_p = tmp_path / "out.pdf"
    _make_text_pdf(before, [
        ["Page One Alpha Schedule", "Cash 100.00"],
        ["Page Two Beta Itemless Target", "Notes Only Here"],
        ["Page Three Gamma Removed Later", "Old Schedule 50.00"],
    ])
    # Insert cover at front so pg_0 -> afterPage 1, pg_1 -> afterPage 2, pg_2 removed!
    _make_text_pdf(after, [
        ["Inserted Cover Sheet 2026", "Transmittal Letter"],
        ["Page One Alpha Schedule", "Cash 100.00"],
        ["Page Two Beta Itemless Target", "Notes Only Here"],
    ])
    b_sha = _sha(before)
    st = os.stat(before)
    now = "2026-12-21T12:00:00.000Z"
    pages = [
        {"id": "pg_0", "source": "S1", "index": 0, "rotate": 0, "w": 612, "h": 792},
        {"id": "pg_1", "source": "S1", "index": 1, "rotate": 0, "w": 612, "h": 792},
        {"id": "pg_2", "source": "S1", "index": 2, "rotate": 0, "w": 612, "h": 792},
    ]
    sess = {
        "formatVersion": 15,
        "sources": [{
            "id": "S1", "path": str(before), "name": "b.pdf", "nPages": 3, "kind": "pdf",
            "fingerprint": {"sha256": b_sha, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)},
            "outline": [],
        }],
        "pages": pages,
        "seq": 30,
        # pg_1 holds ZERO items; only referenced by mk_ref.refTarget!
        "marks": [
            {"id": "mk_ref", "page": "pg_0", "kind": "cross", "nx": 0.2, "ny": 0.2, "size": 24,
             "refTarget": "pg_1", "created": now},
            {"id": "mk_exc", "page": "pg_0", "kind": "tick", "nx": 0.4, "ny": 0.4, "size": 24, "created": now},
            {"id": "mk_gone", "page": "pg_2", "kind": "tick", "nx": 0.5, "ny": 0.5, "size": 24, "created": now},
        ],
        "tapes": [
            {"id": "tp_exc", "page": "pg_0", "nx": 0.6, "ny": 0.6, "title": "Cash tie",
             "entries": [{"value": 100.0, "op": "+"}], "created": now},
        ],
        "footingExceptions": [
            {
                "id": "fx_linked", "page": "pg_0", "detail": "Linked open variance", "actor": "human",
                "tapeId": "tp_exc", "markId": "mk_exc", "created": now, "followUps": [],
            },
            {
                "id": "fx_gone", "page": "pg_0", "detail": "Variance referencing removed-page mark", "actor": "human",
                "markId": "mk_gone", "created": now, "followUps": [],
            },
        ],
    }
    _parse_session_check(sess)
    binder_mod.export_binder({
        "sources": {"S1": str(before)}, "pages": pages, "bookmarks": [], "annotations": [], "links": [],
        "flatten": False, "session": sess, "output": str(binder_p),
    })

    bi = index_document(before, render_visual=True)
    ai = index_document(after, render_visual=True)
    al = align_documents(bi, ai)
    prev = preview_rollforward(al, prior_binder_path=binder_p, before_pdf_path=before, after_pdf_path=after)

    by_id = {it["itemId"]: it for it in prev["items"]}
    # Preview MUST name tapeId tp_exc and markId mk_exc (and mk_gone) in droppedDetails & droppedNotices!
    linked_drops = "\n".join(by_id["exc:fx_linked"]["droppedDetails"])
    assert "tp_exc" in linked_drops, f"Missing tp_exc disclosure: {linked_drops!r}"
    assert "mk_exc" in linked_drops, f"Missing mk_exc disclosure: {linked_drops!r}"
    all_notices = "\n".join(prev["droppedNotices"])
    assert "tp_exc" in all_notices and "mk_exc" in all_notices and "mk_gone" in all_notices

    # Apply ONLY mark:mk_ref — pg_1 has ZERO items in the binder, yet refTarget MUST remap to rf_p_2!
    apply_rollforward(
        prev, revised_after_path=after, output_binder_path=out_p,
        selected_item_ids=["mark:mk_ref"], expected_preview_id=prev["previewId"],
        expected_after_sha256=ai["sha256"], actor_kind="human", prior_binder_path=binder_p,
    )
    with pikepdf.open(str(out_p)) as pdf:
        out_sess = session_store.read_session(pdf)["session"]
    _parse_session_check(out_sess, expectMarks=1)
    assert out_sess["marks"][0]["refTarget"] == "rf_p_2", (
        f"Expected refTarget remapped to rf_p_2, got {out_sess['marks'][0].get('refTarget')!r}"
    )


def test_rf20_uncompared_and_incomplete_pairs_are_one_based_everywhere(tmp_path: Path):
    alignment = {
        "beforeSha256": "a" * 64,
        "afterSha256": "b" * 64,
        "beforePageCount": 3,
        "afterPageCount": 4,
        "mappings": [
            {"beforePage": 0, "afterPage": 1, "beforeLabel": "1", "afterLabel": "2", "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high"},
            {"beforePage": 1, "afterPage": 2, "beforeLabel": "2", "afterLabel": "3", "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high"},
            {"beforePage": 2, "afterPage": 3, "beforeLabel": "3", "afterLabel": "4", "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high"},
        ],
        "groups": [],
        "added": [],
        "removed": [],
        "unresolved": [],
    }
    prev = preview_report_summary(alignment, incomplete_pairs=["1:2"], compared_pairs=["1:2"])
    assert prev["incompletePairs"] == ["p.2 -> p.3"]
    assert prev["incompletePairsZeroBased"] == ["1:2"]
    assert prev["uncomparedPairs"] == ["p.1 -> p.2", "p.3 -> p.4"]
    assert prev["uncomparedPairsZeroBased"] == ["0:1", "2:3"]

    out = export_revision_reports(
        alignment, output_dir=tmp_path, stem="rf20-report",
        incomplete_pairs=["1:2"], compared_pairs=["1:2"],
    )
    payload = json.loads(Path(out["json"]["path"]).read_text(encoding="utf-8"))
    assert payload["incompletePairs"] == ["p.2 -> p.3"]
    assert payload["incompletePairsZeroBased"] == ["1:2"]
    assert payload["uncomparedPairs"] == ["p.1 -> p.2", "p.3 -> p.4"]
    assert payload["uncomparedPairsZeroBased"] == ["0:1", "2:3"]
    lim_text = "\n".join(payload["limitations"])
    assert "p.2 -> p.3" in lim_text
    assert "p.1 -> p.2" in lim_text and "p.3 -> p.4" in lim_text
    assert "1:2" not in lim_text and "0:1" not in lim_text and "2:3" not in lim_text

    wb = openpyxl.load_workbook(out["xlsx"]["path"], read_only=True)
    sum_rows = {str(r[0]): str(r[1]) for r in wb["Summary"].iter_rows(min_row=2, values_only=True)}
    wb.close()
    assert sum_rows["IncompletePairs"] == "p.2 -> p.3"
    assert sum_rows["UncomparedPairs"] == "p.1 -> p.2, p.3 -> p.4"

    pdf_txt = subprocess.run(["pdftotext", out["pdf"]["path"], "-"], capture_output=True, text=True, check=True).stdout
    assert "p.2 -> p.3" in pdf_txt
    assert "p.1 -> p.2" in pdf_txt and "p.3 -> p.4" in pdf_txt
    assert "1:2" not in pdf_txt and "0:1" not in pdf_txt and "2:3" not in pdf_txt
