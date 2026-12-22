"""Stage 1 repair regression tests: A12, B10, B12, B13, B22, C10, C1/C2 engine strict schema & preview."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.production.accessibility import repair_accessibility
from workpaper_engine.production.assembly import (
    add_attachment,
    assemble_documents,
    create_portfolio,
    extract_attachments,
    regenerate_toc,
    remove_attachment,
)
from workpaper_engine.production.cleanup import apply_scan_cleanup
from workpaper_engine.production.cli_dispatch import handle_production_command
from workpaper_engine.production.common import ProductionRefusal, detect_signatures
from workpaper_engine.production.marks_bates import apply_bates_batch, apply_production_marks
from workpaper_engine.production.optimizer import optimize_pdf
from workpaper_engine.production.page_production import crop_pages_batch, normalize_page_sizes
from workpaper_engine.production.standards import convert_pdfa
from workpaper_engine.production.workflows import run_workflow


def _make_basic_pdf(path: Path, text: str = "Cash $8,175.00") -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, text)
    c.showPage()
    c.save()
    return path


def _make_inline_signed_pdf_no_sigflags(path: Path) -> Path:
    """A12: Signature dictionary stored inline in /AcroForm /Fields with NO /SigFlags and NO /Perms."""
    raw = path.with_suffix(".raw.pdf")
    _make_basic_pdf(raw, "Signed Agreement $8,175.00")
    with pikepdf.open(raw) as pdf:
        # Direct (non-indirect) /V dictionary inside field with NO /Type /Sig, NO /ByteRange, NO /SigFlags, NO /Perms
        sig_field = pdf.make_indirect(Dictionary(
            FT=Name("/Sig"),
            T=pikepdf.String("DirectSigField"),
            V=Dictionary(Filter=Name("/Adobe.PPKLite"), SubFilter=Name("/adbe.pkcs7.detached")),
        ))
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([sig_field]))
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def test_a12_detects_direct_sig_field_without_sigflags_and_all_writes_refuse(tmp_path: Path):
    signed = _make_inline_signed_pdf_no_sigflags(tmp_path / "direct_signed.pdf")
    with pikepdf.open(signed) as pdf:
        assert detect_signatures(pdf)["signed"] is True

    ops = [
        lambda o: optimize_pdf(signed, o, profile="office"),
        lambda o: crop_pages_batch(signed, o, margins={"left": 18, "right": 18, "top": 18, "bottom": 18}),
        lambda o: normalize_page_sizes(signed, o, target_size="letter"),
        lambda o: apply_production_marks(signed, o, header_footer={"header": {"left": "X"}}),
        lambda o: repair_accessibility(signed, o, title="T", language="en-US"),
        lambda o: convert_pdfa(signed, o, profile="pdfa-2b"),
        lambda o: apply_scan_cleanup(signed, o, options={"reduceSpeckle": False}),
    ]
    for idx, fn in enumerate(ops):
        out = tmp_path / f"signed_out_{idx}.pdf"
        with pytest.raises(ProductionRefusal, match="SIGNED_PDF"):
            fn(out)
        assert not out.exists()


def test_b10_assemble_documents_refuses_signed_input(tmp_path: Path):
    signed = _make_inline_signed_pdf_no_sigflags(tmp_path / "signed_in.pdf")
    plain = _make_basic_pdf(tmp_path / "plain_in.pdf", "Plain schedule")
    out = tmp_path / "assembled.pdf"
    with pytest.raises(ProductionRefusal, match="SIGNED_PDF"):
        assemble_documents(
            [{"kind": "document", "sourcePath": str(plain)}, {"kind": "document", "sourcePath": str(signed)}],
            out,
        )
    assert not out.exists()


def test_b12_portfolio_collision_preserves_all_three_distinct_files(tmp_path: Path):
    d1, d2, d3 = tmp_path / "d1", tmp_path / "d2", tmp_path / "d3"
    d1.mkdir()
    d2.mkdir()
    d3.mkdir()
    f1 = d1 / "a.txt"
    f2 = d2 / "a.txt"
    f3 = d3 / "a_2.txt"
    f1.write_bytes(b"PAYLOAD_ONE")
    f2.write_bytes(b"PAYLOAD_TWO")
    f3.write_bytes(b"PAYLOAD_THREE")

    out = tmp_path / "portfolio.pdf"
    res = create_portfolio(
        [
            {"sourcePath": str(f1), "description": "first"},
            {"sourcePath": str(f2), "description": "second"},
            {"sourcePath": str(f3), "description": "third"},
        ],
        out,
    )
    assert res["itemCount"] == 3
    with pikepdf.open(out) as pdf:
        names = list(pdf.attachments.keys())
        assert len(names) == 3, f"Expected 3 unique attachments, got {names}"
        payloads = {pdf.attachments[n].get_file().read_bytes() for n in names}
        assert payloads == {b"PAYLOAD_ONE", b"PAYLOAD_TWO", b"PAYLOAD_THREE"}


def test_b13_workflow_refuse_never_overwrites_existing_report_or_checkpoint(tmp_path: Path):
    src = _make_basic_pdf(tmp_path / "stmt.pdf", "Statement $8,175.00")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    existing_report = out_dir / "stmt_qc_report.json"
    existing_report.write_text('{"keep": "user-data"}\n', encoding="utf-8")

    # E6: Under collision_policy="refuse", preflight refuses BEFORE writing any file
    with pytest.raises(ProductionRefusal, match="OUTPUT_EXISTS"):
        run_workflow("produce-final-qc-report", [src], out_dir, collision_policy="refuse")
    assert existing_report.read_text(encoding="utf-8") == '{"keep": "user-data"}\n'

    # Existing checkpoint file must also be refused when not resuming under refuse policy
    ckpt = tmp_path / "existing.ckpt.json"
    ckpt.write_text('{"keep": "ckpt"}\n', encoding="utf-8")
    with pytest.raises(ProductionRefusal, match="OUTPUT_EXISTS"):
        run_workflow("produce-final-qc-report", [src], out_dir, collision_policy="refuse", checkpoint_path=ckpt, resume=False)
    assert ckpt.read_text(encoding="utf-8") == '{"keep": "ckpt"}\n'


@pytest.mark.parametrize("bad_name", ["../escaped.pdf", "sub/escaped.pdf", "..\\escaped.pdf"])
def test_b22_bates_batch_refuses_path_traversal_output_name(tmp_path: Path, bad_name: str):
    src = _make_basic_pdf(tmp_path / "bates_in.pdf")
    out_dir = tmp_path / "bates_out"
    out_dir.mkdir()
    with pytest.raises(ProductionRefusal, match="INVALID_FILENAME"):
        apply_bates_batch([{"sourcePath": str(src), "outputName": bad_name}], out_dir)
    assert not (tmp_path / "escaped.pdf").exists()


def test_c10_engine_attachment_and_toc_verify_expected_sha256(tmp_path: Path):
    src = _make_basic_pdf(tmp_path / "att_src.pdf")
    att_file = tmp_path / "note.txt"
    att_file.write_bytes(b"hello")
    wrong_sha = "0" * 64

    with pytest.raises(ProductionRefusal, match="SOURCE_CHANGED"):
        regenerate_toc(src, tmp_path / "toc.pdf", expected_sha256=wrong_sha)
    with pytest.raises(ProductionRefusal, match="SOURCE_CHANGED"):
        add_attachment(src, tmp_path / "add.pdf", attachment_path=att_file, expected_sha256=wrong_sha)

    added = tmp_path / "with_att.pdf"
    add_attachment(src, added, attachment_path=att_file)
    with pytest.raises(ProductionRefusal, match="SOURCE_CHANGED"):
        remove_attachment(added, tmp_path / "rm.pdf", name="note.txt", expected_sha256=wrong_sha)
    with pytest.raises(ProductionRefusal, match="SOURCE_CHANGED"):
        extract_attachments(added, tmp_path / "ext", expected_sha256=wrong_sha)


def test_c1_c2_cli_rejects_unknown_keys_and_preview_hashes_nested_inputs(tmp_path: Path):
    bad = handle_production_command({
        "cmd": "production_optimize",
        "path": str(tmp_path / "x.pdf"),
        "output": str(tmp_path / "y.pdf"),
        "sneaky_unknown_key": True,
    })
    assert bad is not None and bad["ok"] is False and bad.get("code") == "UNKNOWN_PARAMETER"

    p1 = _make_basic_pdf(tmp_path / "p1.pdf", "Doc 1")
    p2 = _make_basic_pdf(tmp_path / "p2.pdf", "Doc 2")
    out = tmp_path / "assembled.pdf"
    prev = handle_production_command({
        "cmd": "production_preview",
        "operation": "production_assemble",
        "items": [{"kind": "document", "sourcePath": str(p1)}, {"kind": "document", "sourcePath": str(p2)}],
        "output": str(out),
    })
    assert prev is not None and prev["ok"] is True
    r = prev["result"]
    assert r["inputHashes"][str(p1.resolve())] == sha256(p1.read_bytes()).hexdigest()
    assert r["inputHashes"][str(p2.resolve())] == sha256(p2.read_bytes()).hexdigest()
    assert isinstance(r["willChange"], list) and len(r["willChange"]) > 0
    assert isinstance(r["potentialLosses"], list)
