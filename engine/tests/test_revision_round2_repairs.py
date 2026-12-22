"""Round-2 repair tests covering RF-6, RF-9, RF-14, RF-15, RF-16, RF-17, RF-18."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess

import openpyxl
import pikepdf
from PIL import Image
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine import binder as binder_mod
from workpaper_engine import geometry as geom_mod
from workpaper_engine import session_store
from workpaper_engine.revision.alignment import align_documents
from workpaper_engine.revision.descriptors import RevisionInputError, _AMOUNT_RE, index_document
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


def _make_text_plus_image_pdf(path: Path, header: str, rgb: tuple[int, int, int]) -> None:
    img = Image.new("RGB", (180, 180), rgb)
    buf = BytesIO()
    img.save(buf, format="PNG")
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawString(54, 720, header)
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 54, 480, width=180, height=180)
    c.showPage()
    c.save()


def _make_vector_only_pdf(path: Path, line_y: float) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setLineWidth(4)
    c.line(72, line_y, 350, line_y)
    c.showPage()
    c.save()


def _make_text_pdf(path: Path, pages_lines: list[list[str]], *, rotate: int = 0) -> None:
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


def _wrap_binder(src_pdf: Path, out_binder: Path, *, rotate_delta: int = 0, with_annotations: bool = False) -> dict:
    st = os.stat(src_pdf)
    s_sha = _sha(src_pdf)
    with pikepdf.open(str(src_pdf)) as pdf:
        n_pages = len(pdf.pages)
    pages = [
        {"id": f"pg_{i}", "source": "S1", "index": i, "rotate": rotate_delta, "w": 612, "h": 792}
        for i in range(n_pages)
    ]
    now = "2026-12-21T12:00:00.000Z"
    marks = [
        {"id": "mk_1", "page": "pg_0", "kind": "tick", "nx": 0.9, "ny": 0.1, "size": 24, "author": "SE", "created": now}
    ]
    annotations = []
    if with_annotations:
        annotations = [
            {"kind": "tick", "page": "pg_0", "nx": 0.9, "ny": 0.1, "size": 24, "author": "SE"},
            {"kind": "tape", "page": "pg_0", "nx": 0.5, "ny": 0.5, "lines": ["+ 10.00", "= 10.00"],
             "tape": {"id": "tp_1", "entries": [{"value": 10.0, "op": "+"}]}},
            {"kind": "pagenumber", "page": "pg_0", "nx": 0.94, "ny": 0.94, "text": "1", "size": 9},
        ]
    sess = {
        "formatVersion": 15,
        "sources": [{
            "id": "S1", "path": str(src_pdf), "name": src_pdf.name, "nPages": n_pages, "kind": "pdf",
            "fingerprint": {"sha256": s_sha, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)},
            "outline": [],
        }],
        "pages": pages,
        "seq": 10,
        "marks": marks,
    }
    binder_mod.export_binder({
        "sources": {"S1": str(src_pdf)},
        "pages": pages,
        "bookmarks": [],
        "annotations": annotations,
        "links": [],
        "flatten": False,
        "session": sess,
        "output": str(out_binder),
    })
    return sess


def test_rf6_refuses_same_text_different_picture_and_different_vector_only_pages(tmp_path: Path):
    before_img = tmp_path / "before_img.pdf"
    binder_diff_img_src = tmp_path / "diff_img_src.pdf"
    binder_diff_img = tmp_path / "binder_diff_img.pdf"
    _make_text_plus_image_pdf(before_img, "Header Text Same", (20, 40, 120))
    _make_text_plus_image_pdf(binder_diff_img_src, "Header Text Same", (180, 30, 30))
    _wrap_binder(binder_diff_img_src, binder_diff_img)

    bi = index_document(before_img, render_visual=True)
    al = align_documents(bi, bi)
    with pytest.raises(RevisionInputError) as e1:
        preview_rollforward(al, prior_binder_path=binder_diff_img, before_pdf_path=before_img, after_pdf_path=before_img)
    assert e1.value.code == "PRIOR_BINDER_MISMATCH"

    before_vec = tmp_path / "before_vec.pdf"
    binder_diff_vec_src = tmp_path / "diff_vec_src.pdf"
    binder_diff_vec = tmp_path / "binder_diff_vec.pdf"
    _make_vector_only_pdf(before_vec, 600)
    _make_vector_only_pdf(binder_diff_vec_src, 220)
    _wrap_binder(binder_diff_vec_src, binder_diff_vec)

    bv = index_document(before_vec, render_visual=True)
    alv = align_documents(bv, bv)
    with pytest.raises(RevisionInputError) as e2:
        preview_rollforward(alv, prior_binder_path=binder_diff_vec, before_pdf_path=before_vec, after_pdf_path=before_vec)
    assert e2.value.code == "PRIOR_BINDER_MISMATCH"

    # Genuine app-saved binder with marks, tapes & page numbers MUST still pass!
    good_binder = tmp_path / "good_binder.pdf"
    _wrap_binder(before_img, good_binder, with_annotations=True)
    prev = preview_rollforward(al, prior_binder_path=good_binder, before_pdf_path=before_img, after_pdf_path=before_img)
    assert prev["counts"]["total"] == 1


def test_rf9_dot_leaders_trailing_period_and_whole_amounts_1900_2099():
    res = compare_financial_schedules(
        [
            "2025 2024",
            "Balance Sheet 2024 2023",
            "Cash.......1,234.56",
            "Total was 1,234.56.",
            "Supplies 2000",
            "Supplies $2000",
            "Revenue 1234.56",
            "Expense -1234.56",
            "Reserve (2500.00)",
        ],
        [
            "2025 2024",
            "Balance Sheet 2024 2023",
            "Cash.......9,234.56",
            "Total was 9,234.56.",
            "Supplies 2050",
            "Supplies $2050",
            "Revenue 2234.56",
            "Expense -2234.56",
            "Reserve (3500.00)",
        ],
    )
    by_label = {f.get("label"): f for f in res["findings"]}
    assert by_label["Cash"]["deltaCents"] == 800000
    assert by_label["Total was"]["deltaCents"] == 800000
    # Round 3 rule: bare 2000 -> 2050 is flagged ("may be a year, check"), NOT confirmed; $2000 -> $2050 IS confirmed!
    assert by_label["Supplies"]["deltaCents"] == 5000
    assert by_label["Supplies"]["beforeValue"]["rawText"] == "$2000"
    assert res["flaggedYearCount"] == 1
    assert res["flaggedYearChecks"][0]["label"] == "Supplies"
    assert res["flaggedYearChecks"][0]["message"] == "may be a year, check"
    assert res["flaggedYearChecks"][0]["beforeValue"]["rawText"] == "2000"
    assert res["flaggedYearChecks"][0]["afterValue"]["rawText"] == "2050"
    assert by_label["Revenue"]["deltaCents"] == 100000
    assert by_label["Expense"]["deltaCents"] == -100000
    assert by_label["Reserve"]["deltaCents"] == -100000
    assert not any(k in ("", "2025", "2024") for k in by_label)
    assert _AMOUNT_RE.findall("Cash.......1,234.56 Total was 1234.56.") == ["1,234.56", "1234.56"]


@pytest.mark.parametrize("binder_rot", [0, 90, 180, 270])
@pytest.mark.parametrize("after_rot", [0, 90, 180, 270])
def test_rf14_binder_page_rotate_preserves_printed_spot_all_16_combos(tmp_path: Path, binder_rot: int, after_rot: int):
    before = tmp_path / f"b_{binder_rot}_{after_rot}.pdf"
    after = tmp_path / f"a_{binder_rot}_{after_rot}.pdf"
    binder_p = tmp_path / f"bnd_{binder_rot}_{after_rot}.pdf"
    out_p = tmp_path / f"out_{binder_rot}_{after_rot}.pdf"
    _make_text_pdf(before, [["Unique Rotation Anchor Page", "Total 1,000.00"]])
    _make_text_pdf(after, [["Unique Rotation Anchor Page", "Total 1,000.00"]], rotate=after_rot)
    _wrap_binder(before, binder_p, rotate_delta=binder_rot)

    bi = index_document(before, render_visual=True)
    ai = index_document(after, render_visual=True)
    al = align_documents(bi, ai)
    # Must NOT refuse a turned binder!
    prev = preview_rollforward(al, prior_binder_path=binder_p, before_pdf_path=before, after_pdf_path=after)
    mk_item = prev["items"][0]
    ax, ay = mk_item["afterPoint"]

    # Compare user-space printed spot on turned binder page vs output page!
    b_geom = geom_mod.PageGeom(crop=(0.0, 0.0, 612.0, 792.0), rotate=binder_rot)
    a_geom = geom_mod.PageGeom(crop=(0.0, 0.0, 612.0, 792.0), rotate=after_rot)
    ux_b, uy_b = geom_mod.visual_to_user(b_geom, 0.9, 0.1)
    ux_a, uy_a = geom_mod.visual_to_user(a_geom, ax, ay)
    assert abs(ux_b - ux_a) < 0.01 and abs(uy_b - uy_a) < 0.01, (
        f"binder_rot={binder_rot}, after_rot={after_rot}: ({ux_b},{uy_b}) != ({ux_a},{uy_a})"
    )

    # Apply and verify parseSession accepts
    apply_rollforward(
        prev, revised_after_path=after, output_binder_path=out_p,
        selected_item_ids=[mk_item["itemId"]], expected_preview_id=prev["previewId"],
        expected_after_sha256=ai["sha256"], actor_kind="human", prior_binder_path=binder_p,
    )
    with pikepdf.open(str(out_p)) as pdf:
        _parse_session_check(session_store.read_session(pdf)["session"], expectMarks=1)


def test_rf15_and_rf16_agent_attribution_preserved_and_details_remapped_or_disclosed(tmp_path: Path):
    before = tmp_path / "b.pdf"
    after = tmp_path / "a.pdf"
    binder_p = tmp_path / "bnd.pdf"
    out_p = tmp_path / "out.pdf"
    _make_text_pdf(before, [
        ["Page One Alpha", "Cash 100.00"],
        ["Page Two Beta", "Cash 200.00"],
    ])
    _make_text_pdf(after, [
        ["Page One Alpha", "Cash 100.00"],
        ["Page Two Beta", "Cash 200.00"],
    ])
    b_sha = _sha(before)
    st = os.stat(before)
    now = "2026-12-21T12:00:00.000Z"
    pages = [
        {"id": "pg_0", "source": "S1", "index": 0, "rotate": 0, "w": 612, "h": 792},
        {"id": "pg_1", "source": "S1", "index": 1, "rotate": 0, "w": 612, "h": 792},
    ]
    sess = {
        "formatVersion": 15,
        "sources": [{"id": "S1", "path": str(before), "name": "b.pdf", "nPages": 2, "kind": "pdf",
                     "fingerprint": {"sha256": b_sha, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}, "outline": []}],
        "pages": pages,
        "seq": 30,
        "legend": {"T": "Agreed to trial balance", "F": "Footed"},
        "marks": [
            {"id": "mk_ag", "page": "pg_0", "kind": "tick", "nx": 0.2, "ny": 0.3, "size": 24,
             "by": "agent", "run": "orig_run_99", "note": "SECRET_PRIVATE_NOTE_XYZ", "created": now},
            {"id": "mk_c1", "page": "pg_0", "kind": "conn", "nx": 0.3, "ny": 0.4, "size": 24,
             "text": "1", "refTarget": "pg_1", "peerMarkId": "mk_c2", "created": now},
            {"id": "mk_c2", "page": "pg_1", "kind": "conn", "nx": 0.3, "ny": 0.4, "size": 24,
             "text": "1", "refTarget": "pg_0", "peerMarkId": "mk_c1", "created": now},
        ],
        "links": [
            {"id": "lk_c", "page": "pg_0", "target": "pg_1", "rect": [0.28, 0.38, 0.32, 0.42],
             "connectorFromMarkId": "mk_c1", "connectorToMarkId": "mk_c2", "created": now},
        ],
        "tapes": [
            {
                "id": "tp_src", "page": "pg_0", "nx": 0.6, "ny": 0.6, "title": "Cash tie",
                "entries": [{
                    "value": 100.0, "op": "+",
                    "source": {"page": "pg_0", "rect": [0.1, 0.1, 0.2, 0.15], "text": "100.00", "sourceIndex": 0, "fingerprint": b_sha},
                }],
                "created": now,
            }
        ],
        "footingExceptions": [
            {
                "id": "fx_ag", "page": "pg_0", "detail": "Agent-found variance", "actor": "agent", "run": "orig_run_77",
                "created": now,
                "followUps": [{"actor": "human", "reason": "Checked bank", "by": "SE", "at": now}],
            },
            {
                "id": "fx_w", "page": "pg_0", "detail": "Waived detail", "actor": "human", "created": now, "followUps": [],
                "disposition": {"decision": "waived", "reason": "SECRET_WAIVER_REASON_ABC", "by": "SE", "at": now, "actor": "human"},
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

    # RF-16: Dropped tape source link MUST be disclosed in preview BEFORE apply!
    assert any("source link" in n.lower() for n in prev["droppedNotices"])

    # Human applies items (including agent-authored mark & exception!)
    pick = ["mark:mk_ag", "mark:mk_c1", "mark:mk_c2", "link:lk_c", "tape:tp_src", "legend:current", "exc:fx_ag"]
    apply_rollforward(
        prev, revised_after_path=after, output_binder_path=out_p,
        selected_item_ids=pick, expected_preview_id=prev["previewId"],
        expected_after_sha256=ai["sha256"], actor_kind="human", prior_binder_path=binder_p,
    )
    with pikepdf.open(str(out_p)) as pdf:
        out_sess = session_store.read_session(pdf)["session"]
    _parse_session_check(out_sess, expectMarks=3, expectLinks=1, expectTapes=1, expectOpenExceptions=1)

    # RF-15: Original agent attribution MUST survive human apply!
    ag_mk = next(m for m in out_sess["marks"] if m.get("note") == "SECRET_PRIVATE_NOTE_XYZ")
    assert ag_mk["by"] == "agent" and ag_mk["run"] == "orig_run_99"
    ag_fx = out_sess["footingExceptions"][0]
    assert ag_fx["actor"] == "agent" and ag_fx["run"] == "orig_run_77"

    # RF-16: Follow-ups, legend, refTarget, peerMarkId & link connector IDs ALL carried & remapped!
    assert len(ag_fx["followUps"]) == 1 and ag_fx["followUps"][0]["reason"] == "Checked bank"
    assert out_sess["legend"] == {"T": "Agreed to trial balance", "F": "Footed"}
    conns = [m for m in out_sess["marks"] if m["kind"] == "conn"]
    assert len(conns) == 2
    assert conns[0]["peerMarkId"] == conns[1]["id"]
    assert conns[1]["peerMarkId"] == conns[0]["id"]
    assert conns[0]["refTarget"] in {p["id"] for p in out_sess["pages"]}
    lk = out_sess["links"][0]
    assert {lk["connectorFromMarkId"], lk["connectorToMarkId"]} == {conns[0]["id"], conns[1]["id"]}

    # RF-17 & RF-18: Reports list uncomparedPairs AND leak ZERO private note or waiver reason!
    rep_dir = tmp_path / "reps"
    rep_prev = preview_report_summary(al, rollforward_preview=prev, compared_pairs=[])
    assert rep_prev["uncomparedPairCount"] == 2
    rep = export_revision_reports(al, output_dir=rep_dir, stem="safe", rollforward_preview=prev, compared_pairs=[])
    json_txt = Path(rep["json"]["path"]).read_text(encoding="utf-8")
    pdf_txt = subprocess.run(["pdftotext", rep["pdf"]["path"], "-"], capture_output=True, text=True, check=True).stdout
    wb = openpyxl.load_workbook(rep["xlsx"]["path"], read_only=True)
    xlsx_txt = "\n".join(str(cell) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for cell in row if cell is not None)
    wb.close()
    for secret in ("SECRET_WAIVER_REASON_ABC", "SECRET_PRIVATE_NOTE_XYZ", "payload"):
        assert secret not in json_txt, f"RF-18 leak in JSON: {secret}"
        assert secret not in pdf_txt, f"RF-18 leak in PDF: {secret}"
        assert secret not in xlsx_txt, f"RF-18 leak in XLSX: {secret}"
