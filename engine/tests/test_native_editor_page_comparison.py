"""Every edit compares the other pages with the original, once, and never trusts a changed pair."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pikepdf
import pytest

from test_native_editor_reliability import _sample_pdf
from workpaper_engine.native_editor import verifier
from workpaper_engine.native_editor.api import native_edit_inspect, native_edit_preview
from workpaper_engine.native_editor.models import NativeEditRefusal


@pytest.fixture
def compared(monkeypatch):
    """Every document the comparison opens to draw, starting with nothing remembered."""
    monkeypatch.setattr(verifier, "_last_unchanged", None, raising=False)
    opened: list[bytes] = []
    real = verifier.pdfium.PdfDocument

    def counting(data, *args, **kwargs):
        opened.append(data)
        return real(data, *args, **kwargs)

    monkeypatch.setattr(verifier.pdfium, "PdfDocument", counting)
    return opened


def _with_page_text(data: bytes, index: int, text: bytes) -> bytes:
    with pikepdf.open(BytesIO(data)) as pdf:
        pdf.pages[index].Contents = pdf.make_stream(b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (" + text + b") Tj ET")
        out = BytesIO()
        pdf.save(out, deterministic_id=True)
        return out.getvalue()


def _preview(path: Path, sha: str, texts: list[str]):
    page = native_edit_inspect({"path": str(path), "pageIndex": 1, "includePageImage": False})["page"]
    ops = [{"kind": "replace_paragraph", "paragraphId": page["paragraphs"][0]["id"], "text": t} for t in texts]
    return native_edit_preview({"path": str(path), "expectedSha256": sha, "pageIndex": 1, "operations": ops})


def test_one_edit_compares_the_other_pages_once(tmp_path, monkeypatch):
    src = tmp_path / "src.pdf"
    sha = _sample_pdf(src, pages=3)
    monkeypatch.setattr(verifier, "_last_unchanged", None, raising=False)
    rendered = []
    real = verifier._page_raw_stream_digest
    monkeypatch.setattr(verifier, "_page_raw_stream_digest", lambda obj: rendered.append(1) or real(obj))
    _preview(src, sha, ["Page 2 updated text."])
    # Two other pages, each read once before and once after.
    assert len(rendered) == 4


def test_changed_document_is_refused_right_after_a_pass(tmp_path, compared):
    src = tmp_path / "src.pdf"
    _sample_pdf(src, pages=3)
    before = src.read_bytes()
    good = _with_page_text(before, 1, b"Edited page")
    bad = _with_page_text(good, 2, b"Another page changed too")
    verifier.verify_other_pages_unchanged(before, good, 1)
    seen = len(compared)
    assert seen
    verifier.verify_other_pages_unchanged(before, good, 1)
    assert len(compared) == seen
    for _ in range(2):
        with pytest.raises(NativeEditRefusal) as refused:
            verifier.verify_other_pages_unchanged(before, bad, 1)
        assert refused.value.code == "UNAUTHORIZED_OTHER_PAGE_CHANGE"


def test_a_pass_counts_only_for_the_same_page_and_scale(tmp_path, compared):
    src = tmp_path / "src.pdf"
    _sample_pdf(src, pages=3)
    before = src.read_bytes()
    good = _with_page_text(before, 1, b"Edited page")
    verifier.verify_other_pages_unchanged(before, good, 1)
    seen = len(compared)
    verifier.verify_other_pages_unchanged(before, good, 1, scale=0.5)
    assert len(compared) > seen
    with pytest.raises(NativeEditRefusal):
        verifier.verify_other_pages_unchanged(before, good, 0)


def test_several_edits_still_compare_the_result_with_the_original(tmp_path, monkeypatch):
    src = tmp_path / "src.pdf"
    sha = _sample_pdf(src, pages=3)
    before = src.read_bytes()
    monkeypatch.setattr(verifier, "_last_unchanged", None, raising=False)
    pairs = []
    real = verifier._compare_other_pages
    monkeypatch.setattr(verifier, "_compare_other_pages", lambda b, a, i, s: pairs.append((b, a)) or real(b, a, i, s))
    page = native_edit_inspect({"path": str(src), "pageIndex": 1, "includePageImage": False})["page"]
    box = {"kind": "insert_textbox", "spec": {"bbox": [72, 300, 300, 340], "text": "Added note"}}
    text = {"kind": "replace_paragraph", "paragraphId": page["paragraphs"][0]["id"], "text": "Page 2 updated text."}
    native_edit_preview({"path": str(src), "expectedSha256": sha, "pageIndex": 1, "operations": [text, box]})
    first_after = pairs[0][1]
    assert pairs[0][0] == before
    assert pairs[1][0] == first_after
    assert pairs[2][0] == before and pairs[2][1] == pairs[1][1]
