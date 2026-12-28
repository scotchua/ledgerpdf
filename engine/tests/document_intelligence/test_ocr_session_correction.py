"""Exercise OCR correction through separate production sidecar processes, using only scans."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


ENGINE = Path(__file__).resolve().parents[2]
FONT = ENGINE.parent / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"
CORRECTION = "SyntheticRentalMarker"
TOOL = "document_ocr_correct_word"


def _scan(path: Path) -> None:
    font = ImageFont.truetype(str(FONT), 72)
    pdf = Canvas(str(path), pagesize=(504, 540), invariant=1)
    # Same first word at different positions. Comparing only its text cannot identify the page.
    for y, label in [(180, "Rent 320.41"), (570, "Rent 188.28")]:
        image = Image.new("RGB", (1400, 1500), "white")
        draw = ImageDraw.Draw(image)
        draw.text((180, y), label, fill="black", font=font)
        draw.text((180, 980), "Rent 445.15", fill="black", font=font)
        pdf.drawImage(ImageReader(image), 0, 0, width=504, height=540)
        pdf.showPage()
    pdf.save()


def _call(folder: Path, tool: str, args: dict) -> dict:
    command = {
        "cmd": "docintel_invoke",
        "tool": tool,
        "approved_files": [str(folder / "two pages.pdf")],
        "state_dir": str(folder / "state"),
        "args": args,
    }
    run = subprocess.run(
        [sys.executable, "-B", "-m", "workpaper_engine.cli"],
        cwd=ENGINE, input=json.dumps(command).encode(), capture_output=True, timeout=90,
    )
    reply = json.loads(run.stdout)
    assert run.returncode == (0 if reply["ok"] else 1), (reply, run.stderr)
    envelope = reply["result"]
    assert envelope["ok"] == reply["ok"]
    return envelope


def _recognize(folder: Path, request: dict) -> list[dict]:
    response = _call(folder, "document_ocr_run", request)
    assert response["ok"], response
    pages = response["result"]["pages"]["items"]
    assert [page["pageIndex"] for page in pages] == [0, 1]
    words = [page["words"][0] for page in pages]
    assert [w["text"] for w in words] == ["Rent", "Rent"]
    assert words[0]["wordId"] != words[1]["wordId"]
    assert words[0]["box"] != words[1]["box"]
    for i, word in enumerate(words):
        ref = word["sourceRef"]
        assert ref["fileSha256"] == request["expected_sha256"]
        assert ref["pageIndex"] == i and ref["pageNumber"] == i + 1
        assert ref["box"] == word["box"] and ref["provenance"] == "ocr"
    return words


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    folder = tmp_path_factory.mktemp("ocr session")
    path = folder / "two pages.pdf"
    _scan(path)
    original = path.read_bytes()
    request = {"path": str(path), "expected_sha256": hashlib.sha256(original).hexdigest()}
    words = _recognize(folder, request)
    yield folder, request, words
    assert path.read_bytes() == original
    for file in folder.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert CORRECTION.encode(encoding) not in data, file
                if file.is_relative_to(folder / "state"):
                    assert words[0]["text"].encode(encoding) not in data, file


def _edit(request: dict, word: dict) -> dict:
    return {
        **request, "page_index": word["sourceRef"]["pageIndex"], "word_id": word["wordId"],
        "original_text": word["text"], "corrected_text": CORRECTION, "source_box": word["box"],
    }


def test_correction_is_bound_to_the_recognized_word_and_session(scanned):
    folder, request, words = scanned
    for word in reversed(words):
        response = _call(folder, TOOL, _edit(request, word))
        assert response["ok"], response
        result = response["result"]
        assert result["correctionId"]
        assert result["sessionOnly"] is True
        assert result["fileSha256"] == request["expected_sha256"]
        assert result["pageIndex"] == word["sourceRef"]["pageIndex"]
        assert result["wordId"] == word["wordId"]
        assert result["originalText"] == word["text"]
        assert result["correctedText"] == CORRECTION
        assert result["sourceRef"] == word["sourceRef"]
    # A fresh process with the same state directory must recognize the untouched words.
    assert _recognize(folder, request) == words


def _refused(response: dict) -> None:
    assert not response["ok"], response
    assert response["error"]["code"] and response["error"]["code"] != "INTERNAL_ERROR", response
    assert not response.get("result"), response


@pytest.mark.parametrize("field,value", [
    ("page_index", 1), ("word_id", "missing"), ("original_text", "Rentals"),
    ("corrected_text", "   "), ("corrected_text", "Rent"),
    ("source_box", None), ("source_box", [0, 0, 1]), ("source_box", [0, 0, 1, 1, 1]),
    ("source_box", [-0.1, 0, 1, 1]), ("source_box", [0, 0, 1.1, 1]),
    ("source_box", [0, 0, 10**400, 1]),
    ("source_box", [0, False, 1, 1]), ("source_box", [0, 0, "1", 1]),
    ("source_box", [0, 0, 0, 1]), ("source_box", [0, 1, 1, 0]),
    ("path", None), ("expected_sha256", None), ("page_index", None),
    ("word_id", None), ("original_text", None), ("corrected_text", None),
])
def test_incomplete_stale_or_noop_correction_is_refused(scanned, field, value):
    folder, request, words = scanned
    args = _edit(request, words[0])
    if value is None:
        del args[field]
    else:
        args[field] = value
    _refused(_call(folder, TOOL, args))


def test_equal_bytes_outside_the_grant_are_refused(scanned):
    folder, request, words = scanned
    sibling = folder / "other.pdf"
    original = Path(request["path"]).read_bytes()
    sibling.write_bytes(original)
    _refused(_call(folder, TOOL, {**_edit(request, words[0]), "path": str(sibling)}))
    assert sibling.read_bytes() == original


def test_replaced_file_with_identical_printed_words_is_refused(scanned, tmp_path):
    folder, request, words = scanned
    path = tmp_path / "two pages.pdf"
    changed = Path(request["path"]).read_bytes() + b"\n% Revision two\n"
    path.write_bytes(changed)
    _refused(_call(tmp_path, TOOL, {**_edit(request, words[0]), "path": str(path)}))
    assert path.read_bytes() == changed


def test_same_word_on_the_same_page_must_match_its_printed_location(scanned):
    folder, request, words = scanned
    first = words[0]
    response = _call(folder, "document_ocr_run", {**request, "pages": [0]})
    assert response["ok"], response
    page = response["result"]["pages"]["items"][0]
    matches = [w for w in page["words"] if w["text"] == first["text"]]
    assert len(matches) == 2
    second = matches[1]
    assert first["box"][3] < second["box"][1]
    assert first["wordId"] != second["wordId"]
    for actual, wrong in [(first, second), (second, first)]:
        args = _edit(request, actual)
        _refused(_call(folder, TOOL, {**args, "source_box": wrong["box"]}))
        accepted = _call(folder, TOOL, args)
        assert accepted["ok"], accepted
        assert accepted["result"]["sourceRef"] == actual["sourceRef"]


def test_region_word_cannot_retarget_the_first_match_on_a_full_page(scanned):
    folder, request, words = scanned
    region = _call(folder, "document_ocr_region", {**request, "pages": [0], "region": [0, 0.5, 1, 1]})
    assert region["ok"], region
    cropped = region["result"]["pages"]["items"][0]["words"][0]
    assert cropped["text"] == words[0]["text"]
    assert cropped["box"][1] > words[0]["box"][3]
    # Simulate a crop-local ID reused for the upper word. Geometry must still rule it out.
    _refused(_call(folder, TOOL, {**_edit(request, cropped), "word_id": words[0]["wordId"]}))


def test_preview_bound_to_recognition_bytes(tmp_path: Path, monkeypatch):
    """Replacing a manually picked PDF in place must not rebind old OCR rectangles."""
    import pypdfium2
    from workpaper_engine.cli import handle

    source = tmp_path / "original scan.pdf"
    _scan(source)
    original = source.read_bytes()
    sha = hashlib.sha256(original).hexdigest()
    command = {
        "cmd": "docintel_render_page", "path": str(source), "page_index": 1,
        "approved_files": [str(source)], "state_dir": str(tmp_path / "state"),
    }
    plain = handle(command)["result"]["result"]
    assert plain["pageIndex"] == 1 and plain["pngDataUrl"].startswith("data:image/png;base64,")
    bound = {**command, "expected_sha256": sha}
    replacement = tmp_path / "replacement.pdf"
    pdf = Canvas(str(replacement), pagesize=(504, 540), invariant=1)
    for _ in range(2):
        pdf.drawString(100, 250, "Different evidence")
        pdf.showPage()
    pdf.save()

    real_open = pypdfium2.PdfDocument

    def swap_before_render(data):
        source.write_bytes(replacement.read_bytes())
        return real_open(data)

    with monkeypatch.context() as m:
        m.setattr(pypdfium2, "PdfDocument", swap_before_render)
        pixels = handle(bound)["result"]["result"]
    assert pixels == {**plain, "fileSha256": sha}
    assert handle(command)["result"]["result"]["pngDataUrl"] != plain["pngDataUrl"]
    stale = handle(bound)
    assert not stale["ok"] and stale["result"]["error"]["code"] == "STALE_DOCUMENT_SHA256"
    assert "pngDataUrl" not in json.dumps(stale)
