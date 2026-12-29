"""Comprehensive tests for real Session rollforward (RF-1..RF-8), reconciled reports (RF-11),
and packaged font lookup (RF-12)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys

import openpyxl
import pypdfium2 as pdfium
import pikepdf
from PIL import Image
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine import binder as binder_mod
from workpaper_engine import session_store
from workpaper_engine.revision import reports as reports_mod
from workpaper_engine.revision.alignment import align_documents
from workpaper_engine.revision.descriptors import RevisionInputError, index_document
from workpaper_engine.revision.reports import excel_safe_str, export_revision_reports, preview_report_summary
from workpaper_engine.revision.rollforward import apply_rollforward, preview_rollforward
from workpaper_engine.revision.session_store_compare import (
    create_comparison_session,
    load_comparison_session,
    record_reviewer_action,
    redo_reviewer_action,
    save_comparison_session,
    undo_reviewer_action,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "app"


def _sha(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _validate_with_real_parse_session(session_obj: dict, **expects) -> dict:
    """Bundle and invoke the real app `parseSession` verifier on a Session dict."""
    out_cjs = APP_DIR / "out" / "verify-revision-parse-session.cjs"
    if not out_cjs.is_file():
        esbuild_bin = APP_DIR / "node_modules" / ".bin" / ("esbuild.cmd" if os.name == "nt" else "esbuild")
        subprocess.run(
            [
                str(esbuild_bin),
                str(APP_DIR / "scripts" / "verify-revision-parse-session.ts"),
                "--bundle",
                "--platform=node",
                "--format=cjs",
                f"--outfile={out_cjs}",
                "--log-level=warning",
            ],
            check=True,
            cwd=str(APP_DIR),
        )
    proc = subprocess.run(
        ["node", str(out_cjs)],
        input=json.dumps({"session": session_obj, **expects}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, f"parseSession failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def _make_pdf(path: Path, pages_lines: list[list[str]], *, rotate: int = 0) -> str:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for lines in pages_lines:
        y = 720
        for ln in lines:
            c.drawString(54, y, ln)
            y -= 18
        c.showPage()
    c.save()
    if rotate:
        with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
            for p in pdf.pages:
                p.obj[pikepdf.Name("/Rotate")] = rotate
            pdf.save(str(path))
    return _sha(path)


def _make_real_prior_binder(before_pdf: Path, out_binder: Path, *, reorder: bool = False) -> dict:
    """Build a real format-15 binder session accepted by `parseSession`."""
    b_sha = _sha(before_pdf)
    st = os.stat(before_pdf)
    with pikepdf.open(str(before_pdf)) as pdf:
        n_pages = len(pdf.pages)
    indices = list(reversed(range(n_pages))) if reorder else list(range(n_pages))
    pages = [
        {"id": f"pg_{i}", "source": "S1", "index": src_idx, "rotate": 0, "w": 612, "h": 792}
        for i, src_idx in enumerate(indices)
    ]
    sources = [
        {
            "id": "S1",
            "path": str(before_pdf),
            "name": before_pdf.name,
            "nPages": n_pages,
            "kind": "pdf",
            "fingerprint": {"sha256": b_sha, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)},
            "outline": [],
        }
    ]
    now = "2026-12-21T12:00:00.000Z"
    session = {
        "formatVersion": 15,
        "sources": sources,
        "pages": pages,
        "seq": 20,
        "bookmarks": [{"id": "bm_1", "page": "pg_0", "title": "Balance Sheet", "depth": 0}],
        "marks": [
            {"id": "mk_1", "page": "pg_0", "kind": "tick", "nx": 0.2, "ny": 0.3, "size": 24, "author": "SE", "created": now},
            {"id": "mk_2", "page": "pg_1", "kind": "note", "nx": 0.4, "ny": 0.5, "size": 24, "note": "Unchanged schedule note", "created": now},
        ],
        "links": [
            {"id": "lk_1", "page": "pg_0", "target": "pg_1", "rect": [0.1, 0.2, 0.3, 0.25], "label": "Tie to Sch B", "created": now},
            {"id": "lk_bad", "page": "pg_0", "target": "pg_1", "label": "Missing rect link", "created": now},
        ],
        "tapes": [
            {
                "id": "tp_1",
                "page": "pg_0",
                "nx": 0.6,
                "ny": 0.4,
                "title": "Cash footing",
                "entries": [{"value": 100.0, "op": "+"}, {"value": 150.0, "op": "+"}],
                "footing": {"expectedCents": 50000, "toleranceCents": 0},
                "created": now,
            }
        ],
        "shapes": [
            {"id": "sh_1", "page": "pg_1", "kind": "rect", "nx": 0.1, "ny": 0.1, "nx2": 0.3, "ny2": 0.2, "color": "blue", "width": 1.5, "created": now}
        ],
        "footingExceptions": [
            {
                "id": "fx_open",
                "page": "pg_0",
                "detail": "Unresolved $250 variance",
                "actor": "human",
                "created": now,
                "followUps": [],
                "proposals": [
                    {
                        "decision": "waived",
                        "reason": "Agent proposal must never carry over",
                        "by": "AI",
                        "at": now,
                        "actor": "agent",
                        "run": "r_old_1",
                    }
                ],
            },
            {
                "id": "fx_waived",
                "page": "pg_0",
                "detail": "Prior waived $50 variance",
                "actor": "human",
                "created": now,
                "followUps": [],
                "disposition": {
                    "decision": "waived",
                    "reason": "Immaterial prior year",
                    "by": "SE",
                    "at": now,
                    "actor": "human",
                },
            },
        ],
        "statuses": {
            "pg_0": {"status": "reviewed", "by": "SE", "at": now},
        },
        "sectionSignoffs": [
            {
                "id": "so_1",
                "role": "reviewer",
                "initials": "SE",
                "date": "2026-12-21",
                "at": now,
                "actor": "human",
                "title": "Balance Sheet Section",
                "pages": [{"id": "pg_0", "fingerprint": b_sha, "sourceIndex": 0}],
            }
        ],
        "handoff": {
            "version": 1,
            "recordedAt": now,
            "by": "agent",
            "run": "h_old_1",
            "inputs": [{"path": "prior.pdf", "disposition": "included", "reason": "Prior year input", "pageIds": ["pg_0"], "sha256": b_sha}],
            "checks": [],
            "findings": [],
            "resolutions": {},
        },
    }
    _validate_with_real_parse_session(session)
    binder_mod.export_binder({
        "sources": {"S1": str(before_pdf)},
        "pages": pages,
        "bookmarks": [{"title": "Balance Sheet", "page": "pg_0", "children": []}],
        "annotations": [],
        "links": [],
        "flatten": False,
        "session": session,
        "output": str(out_binder),
    })
    return session


def test_comparison_session_journal_undo_redo_and_stale_detection(tmp_path: Path):
    b = tmp_path / "b.pdf"
    a = tmp_path / "a.pdf"
    b_sha = _make_pdf(b, [["Page 1"]])
    a_sha = _make_pdf(a, [["Page 1"]])

    sess = create_comparison_session(
        before_sha256=b_sha, after_sha256=a_sha, before_name="b.pdf", after_name="a.pdf", settings_hash="abc"
    )
    sess = record_reviewer_action(sess, action="pin", actor_kind="human", author="SE", before_page=0, after_page=0)
    assert sess["overrides"]["pins"] == [[0, 0]]
    sess = undo_reviewer_action(sess)
    assert sess["overrides"]["pins"] == []
    sess = redo_reviewer_action(sess)
    assert sess["overrides"]["pins"] == [[0, 0]]

    out = tmp_path / "cmp.json"
    save_comparison_session(sess, out)
    loaded = load_comparison_session(out, before_path=b, after_path=a)
    assert loaded["overrides"]["pins"] == [[0, 0]]

    _make_pdf(b, [["Page 1 Modified"]])
    with pytest.raises(RevisionInputError) as exc_info:
        load_comparison_session(out, before_path=b, after_path=a)
    assert exc_info.value.code == "SOURCE_CHANGED"


def test_rf1_to_rf8_real_session_inventory_validation_tamper_and_parse_session(tmp_path: Path):
    before = tmp_path / "before.pdf"
    after = tmp_path / "after.pdf"
    prior_binder = tmp_path / "prior_binder.pdf"
    wrong_binder = tmp_path / "wrong_binder.pdf"
    reordered_binder = tmp_path / "reordered_binder.pdf"
    other_pdf = tmp_path / "other.pdf"
    out_human = tmp_path / "out_human.pdf"
    out_agent = tmp_path / "out_agent.pdf"

    _make_pdf(before, [
        ["Balance Sheet FY2024", "Cash Reserve  $10,000.00"],
        ["Schedule B - Unchanged", "Term Loan A  $50,000.00"],
        ["Schedule C - Rotated", "Fixed Assets  $80,000.00"],
    ])
    # Page 0 changed by $0.01 (RF-7); Page 1 unchanged (transferable!); Page 2 rotated 90 deg (RF-4)
    _make_pdf(after, [
        ["Cover Sheet 2025", "Transmittal"],
        ["Balance Sheet FY2024", "Cash Reserve  $10,000.01"],
        ["Schedule B - Unchanged", "Term Loan A  $50,000.00"],
        ["Schedule C - Rotated", "Fixed Assets  $80,000.00"],
    ])
    with pikepdf.open(str(after), allow_overwriting_input=True) as pdf:
        pdf.pages[3].obj[pikepdf.Name("/Rotate")] = 90
        pdf.save(str(after))

    _make_pdf(other_pdf, [["Completely different doc"], ["Another unrelated page"], ["Third unrelated page"]])
    sess = _make_real_prior_binder(before, prior_binder, reorder=False)
    _make_real_prior_binder(other_pdf, wrong_binder, reorder=False)
    _make_real_prior_binder(before, reordered_binder, reorder=True)

    bi = index_document(before, render_visual=True)
    ai = index_document(after, render_visual=True)
    al = align_documents(bi, ai)

    # RF-6: refuse different binder AND reordered binder
    with pytest.raises(RevisionInputError) as e1:
        preview_rollforward(al, prior_binder_path=wrong_binder, before_pdf_path=before, after_pdf_path=after)
    assert e1.value.code == "PRIOR_BINDER_MISMATCH"
    with pytest.raises(RevisionInputError) as e2:
        preview_rollforward(al, prior_binder_path=reordered_binder, before_pdf_path=before, after_pdf_path=after)
    assert e2.value.code == "PRIOR_BINDER_MISMATCH"

    # Real preview — NO caller-supplied changed_before_pages! Engine computes it itself (RF-7).
    prev = preview_rollforward(al, prior_binder_path=prior_binder, before_pdf_path=before, after_pdf_path=after)
    assert 0 in prev["changedBeforePages"], "RF-7: engine must detect page 0 changed by $0.01"

    # RF-3: total inventory count equals EVERY item in the real Session
    expected_total = (
        len(sess["bookmarks"])
        + len(sess["marks"])
        + len(sess["links"])
        + len(sess["tapes"])
        + len(sess["shapes"])
        + len(sess["footingExceptions"])
        + len(sess["statuses"])
        + len(sess["sectionSignoffs"])
        + 1  # handoff
    )
    assert prev["counts"]["total"] == expected_total

    by_id = {it["itemId"]: it for it in prev["items"]}
    # RF-1: dispositioned exception ALWAYS refused
    assert by_id["exc:fx_waived"]["classification"] == "refused_policy"
    # RF-3: statuses, sectionSignoffs, handoff ALWAYS refused
    assert by_id["status:pg_0"]["classification"] == "refused_policy"
    assert by_id["signoff:so_1"]["classification"] == "refused_policy"
    assert by_id["handoff:current"]["classification"] == "refused_policy"
    # RF-4: missing rect link refused as unsupported (never defaulted!)
    assert by_id["link:lk_bad"]["classification"] == "unsupported"
    assert by_id["link:lk_bad"]["afterRect"] is None
    # RF-7: marks, tapes, links, open exception on changed page 0 are uncertain, NOT transferable!
    assert by_id["mark:mk_1"]["classification"] == "uncertain"
    assert by_id["tape:tp_1"]["classification"] == "uncertain"
    assert by_id["exc:fx_open"]["classification"] == "uncertain"
    assert by_id["link:lk_1"]["classification"] == "uncertain"
    # Unchanged page 1 mark & shape are transferable!
    assert by_id["mark:mk_2"]["classification"] == "transferable"
    assert by_id["shape:sh_1"]["classification"] == "transferable"

    # RF-5: selecting an unsupported item (no target page) fails BEFORE writing
    with pytest.raises(RevisionInputError) as e5:
        apply_rollforward(
            prev,
            revised_after_path=after,
            output_binder_path=out_human,
            selected_item_ids=["link:lk_bad"],
            expected_preview_id=prev["previewId"],
            expected_after_sha256=ai["sha256"],
        )
    assert e5.value.code == "ITEM_NOT_ELIGIBLE"
    assert not out_human.exists()

    # RF-8: tampered classification refused!
    bad_cls = json.loads(json.dumps(prev))
    next(i for i in bad_cls["items"] if i["itemId"] == "exc:fx_waived")["classification"] = "transferable"
    with pytest.raises(RevisionInputError) as e8a:
        apply_rollforward(
            bad_cls, revised_after_path=after, output_binder_path=out_human,
            selected_item_ids=["mark:mk_2"], expected_preview_id=prev["previewId"], expected_after_sha256=ai["sha256"],
        )
    assert e8a.value.code == "PREVIEW_TAMPERED"

    # RF-8: tampered payload refused!
    bad_pay = json.loads(json.dumps(prev))
    next(i for i in bad_pay["items"] if i["itemId"] == "mark:mk_2")["payload"]["note"] = "TAMPERED"
    with pytest.raises(RevisionInputError) as e8b:
        apply_rollforward(
            bad_pay, revised_after_path=after, output_binder_path=out_human,
            selected_item_ids=["mark:mk_2"], expected_preview_id=prev["previewId"], expected_after_sha256=ai["sha256"],
        )
    assert e8b.value.code == "PREVIEW_TAMPERED"

    # Valid human apply of eligible items (including explicitly selected uncertain items on p.0)
    pick_ids = ["bm:bm_1", "mark:mk_1", "mark:mk_2", "link:lk_1", "tape:tp_1", "shape:sh_1", "exc:fx_open"]
    res_h = apply_rollforward(
        prev,
        revised_after_path=after,
        output_binder_path=out_human,
        selected_item_ids=pick_ids,
        expected_preview_id=prev["previewId"],
        expected_after_sha256=ai["sha256"],
        actor_kind="human",
    )
    assert res_h["transferredCount"] == len(pick_ids)
    assert res_h["preservedOpenExceptions"] == 1
    with pikepdf.open(str(out_human)) as pdf_h:
        out_sess_h = session_store.read_session(pdf_h)["session"]
    # RF-2: real app parseSession MUST accept output session with zero errors!
    _validate_with_real_parse_session(
        out_sess_h,
        expectBookmarks=1,
        expectMarks=2,
        expectLinks=1,
        expectTapes=1,
        expectShapes=1,
        expectOpenExceptions=1,
        forbidDisposition=True,
        forbidStatuses=True,
        forbidSignoffs=True,
        forbidHandoff=True,
    )

    # RF-8: agent apply stamps by='agent', run, actor='agent', and journal entry!
    res_a = apply_rollforward(
        prev,
        revised_after_path=after,
        output_binder_path=out_agent,
        selected_item_ids=pick_ids,
        expected_preview_id=prev["previewId"],
        expected_after_sha256=ai["sha256"],
        actor_kind="agent",
        agent_run="rev_agent_test01",
    )
    with pikepdf.open(str(out_agent)) as pdf_a:
        out_sess_a = session_store.read_session(pdf_a)["session"]
    _validate_with_real_parse_session(
        out_sess_a,
        expectAgentRun="rev_agent_test01",
        expectBookmarks=1,
        expectMarks=2,
        expectLinks=1,
        expectTapes=1,
        expectShapes=1,
        expectOpenExceptions=1,
        forbidDisposition=True,
        forbidStatuses=True,
        forbidSignoffs=True,
        forbidHandoff=True,
    )
    assert res_a["agentRun"] == "rev_agent_test01"


def test_rf7_image_page_same_image_changed_vector_content(tmp_path: Path):
    """RF-7: image page with identical image bytes but different vector overlay marks page changed."""
    b = tmp_path / "img_b.pdf"
    a = tmp_path / "img_a.pdf"
    img = Image.new("RGB", (200, 200), (245, 245, 245))
    for x in range(30, 170):
        for y in range(40, 140):
            img.putpixel((x, y), (40, 60, 100))
    buf = BytesIO()
    img.save(buf, format="PNG")
    raw_png = buf.getvalue()

    for p, draw_line in [(b, False), (a, True)]:
        c = canvas.Canvas(str(p), pagesize=letter, invariant=1)
        c.drawImage(ImageReader(BytesIO(raw_png)), 72, 400, width=200, height=200)
        if draw_line:
            c.setLineWidth(3)
            c.line(72, 350, 300, 350)
        c.showPage()
        c.save()

    bi = index_document(b, render_visual=True)
    ai = index_document(a, render_visual=True)
    al = align_documents(bi, ai)
    sess = {
        "formatVersion": 12,
        "sources": [],
        "pages": [{"id": "pg_0", "source": "S1", "index": 0, "rotate": 0}],
        "seq": 1,
        "marks": [{"id": "mk_1", "page": "pg_0", "kind": "tick", "nx": 0.5, "ny": 0.5, "size": 24}],
    }
    prev = preview_rollforward(al, prior_session=sess, before_pdf_path=b, after_pdf_path=a)
    assert 0 in prev["changedBeforePages"]
    assert prev["items"][0]["classification"] == "uncertain"


def test_rf11_reports_all_sections_over_120_mappings_and_reconciled(tmp_path: Path):
    """RF-11: PDF includes >120 mappings + all sections; XLSX has all 9 sheets matching actual rows."""
    mappings = [
        {
            "beforePage": i, "afterPage": i, "beforeLabel": f"A-{i+1}", "afterLabel": f"B-{i+1}",
            "kind": "equal", "status": "matched", "score": 1.0, "confidence": "high",
        }
        for i in range(135)
    ]
    alignment = {
        "beforeSha256": "a" * 64,
        "afterSha256": "b" * 64,
        "beforePageCount": 136,
        "afterPageCount": 137,
        "mappings": mappings,
        "groups": [{"kind": "split", "beforePages": [135], "afterPages": [135, 136], "score": 0.9}],
        "added": [{"afterPage": 136, "afterLabel": "COV", "kind": "added"}],
        "removed": [{"beforePage": 135, "beforeLabel": "OLD", "kind": "removed"}],
        "unresolved": [{"side": "before", "beforePage": 135, "reason": "ambiguous", "explanation": "dup"}],
    }
    fin = [{"kind": "one_cent_change", "label": "=SUM(1,1)", "beforeValue": {"rawText": "10.00"}, "afterValue": {"rawText": "10.01"}, "deltaCents": 1}]
    rf = {"items": [{"itemId": "bm:1", "kind": "bookmark", "label": "Sheet", "classification": "transferable", "beforePage": 0, "afterPage": 0, "reason": "ok"}]}
    decs = [{"at": "2026-12-21T00:00:00Z", "actorKind": "human", "action": "pin", "reason": "confirmed"}]

    prev = preview_report_summary(alignment, financial_findings=fin, rollforward_preview=rf, decisions=decs)
    assert prev["embedsEditableSession"] is False

    out = export_revision_reports(
        alignment, output_dir=tmp_path, stem="full-rep",
        financial_findings=fin, rollforward_preview=rf, decisions=decs,
        incomplete_pairs=["2:2"],
    )
    assert out["reconciled"] is True
    assert out["writtenCounts"]["pdf"]["matchedPages"] == 135
    assert out["writtenCounts"]["xlsx"]["matchedPages"] == 135
    assert out["writtenCounts"]["xlsx"]["rollforwardItems"] == 1
    assert out["writtenCounts"]["xlsx"]["reviewerDecisions"] == 1

    wb = openpyxl.load_workbook(out["xlsx"]["path"], read_only=True)
    expected_sheets = {"Summary", "Mappings", "Groups", "Added", "Removed", "Unresolved", "FinancialFindings", "Rollforward", "Decisions"}
    assert expected_sheets <= set(wb.sheetnames)
    assert wb["FinancialFindings"]["B2"].value == "'=SUM(1,1)"
    wb.close()
    assert excel_safe_str("=1+1").startswith("'")

    # Confirm PDF contains the actual text of >120th mapping + all promised sections
    with pikepdf.open(out["pdf"]["path"]) as pdf:
        assert "/StructTreeRoot" in pdf.Root
    txt = subprocess.run(["pdftotext", out["pdf"]["path"], "-"], capture_output=True, text=True, check=True).stdout
    assert "p.135 (A-135)" in txt
    assert "Split / Merge Groups (1)" in txt
    assert "Added Pages (1)" in txt
    assert "Removed Pages (1)" in txt
    assert "Unresolved / Ambiguous Items (1)" in txt
    assert "Financial Schedule Findings (1)" in txt
    assert "Rollforward Inventory (1)" in txt
    assert "Reviewer Decision History (1)" in txt


def test_rf12_packaged_font_lookup(monkeypatch, tmp_path: Path):
    """RF-12: _font_candidate_dirs prefers frozen sys._MEIPASS/workpaper_engine/reference_fonts."""
    fake_bundle = tmp_path / "meipass"
    ref_dir = fake_bundle / "workpaper_engine" / "reference_fonts"
    ref_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)
    dirs = reports_mod._font_candidate_dirs()
    assert dirs[0] == ref_dir


@pytest.mark.parametrize("digits", [16, 66, 407, 3000])
def test_reports_keep_every_digit_of_a_difference(tmp_path: Path, digits):
    exact = "-" + "9" * digits
    fin = [{"kind": "changed", "label": "Cash", "beforeValue": {"rawText": "10.00"}, "afterValue": {"rawText": "x"},
            "deltaCents": None, "deltaCentsExact": exact}]
    out = export_revision_reports({"beforeSha256": "a" * 64, "afterSha256": "b" * 64, "beforePageCount": 1,
                                   "afterPageCount": 1, "mappings": [], "groups": [], "added": [], "removed": [],
                                   "unresolved": []}, output_dir=tmp_path, stem="long", financial_findings=fin)
    with pdfium.PdfDocument(out["pdf"]["path"]) as pdf:
        text = "".join(page.get_textpage().get_text_range() for page in pdf)
    assert exact in "".join(text.split())
    book = openpyxl.load_workbook(out["xlsx"]["path"], read_only=True)
    assert list(book["FinancialFindings"].values)[1][4] == exact


@pytest.mark.parametrize("value", ["=1+1", "=1+1+1+1+1+1+1+1+1", "+12345678901234567", "abc"])
def test_a_difference_that_is_not_a_number_is_never_a_formula(tmp_path: Path, value):
    fin = [{"kind": "changed", "label": "Cash", "deltaCentsExact": value}]
    out = export_revision_reports({"beforeSha256": "a" * 64, "afterSha256": "b" * 64, "beforePageCount": 1,
                                   "afterPageCount": 1, "mappings": [], "groups": [], "added": [], "removed": [],
                                   "unresolved": []}, output_dir=tmp_path, stem="bad", financial_findings=fin)
    cell = openpyxl.load_workbook(out["xlsx"]["path"])["FinancialFindings"].cell(2, 5)
    assert cell.data_type == "s" and value in cell.value


def test_error_words_from_a_page_stay_text_in_every_sheet(tmp_path: Path):
    fin = [{"kind": "changed", "label": "#REF!", "deltaCentsExact": "#N/A",
            "beforeValue": {"rawText": "#DIV/0!"}, "afterValue": {"rawText": "#VALUE!"}}]
    out = export_revision_reports({"beforeSha256": "a" * 64, "afterSha256": "b" * 64, "beforePageCount": 1,
                                   "afterPageCount": 1, "mappings": [], "groups": [],
                                   "added": [{"afterPage": 0, "afterLabel": "#NAME?"}], "removed": [],
                                   "unresolved": []}, output_dir=tmp_path, stem="words", financial_findings=fin)
    book = openpyxl.load_workbook(out["xlsx"]["path"])
    found = {cell.value: cell.data_type for sheet in book for row in sheet.iter_rows() for cell in row
             if str(cell.value).startswith("#")}
    assert found == dict.fromkeys(["#REF!", "#N/A", "#DIV/0!", "#VALUE!", "#NAME?"], "s")
