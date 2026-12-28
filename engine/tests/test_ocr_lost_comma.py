"""An amount read whole must not end up as two words because other readings lost its comma."""
from __future__ import annotations

from PIL import Image
import pytest

from workpaper_engine.document_intelligence import ocr_engine
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, PreprocessResult
from workpaper_engine.ocr_careful import divides_an_amount

WHOLE = [.5, .5, .6, .52]
LEFT = [.5, .5, .53, .52]
RIGHT = [.545, .5, .6, .52]


def test_only_the_halves_of_a_known_amount_divide_it():
    halves = [("$12", LEFT), ("345.67", RIGHT)]
    assert divides_an_amount(halves, [("$12,345.67", WHOLE)])
    assert divides_an_amount(halves, [("-$12,345.67", WHOLE)])
    assert not divides_an_amount([("$12,345.67", WHOLE)], [("$12,345.67", WHOLE)])
    assert not divides_an_amount(halves, halves)  # neighboring cells in both
    assert not divides_an_amount(halves, [("$12,345.67", [.5, .7, .6, .72])])  # another row
    assert not divides_an_amount([("$12,", LEFT), ("345.67", RIGHT)], [("$12,345.67", WHOLE)])  # joined later


def multipass(monkeypatch, careful, candidate):
    """Run the candidate search with these words from the careful reading and from one candidate image."""
    page = Image.new("L", (600, 800), 255)

    def raw(words, conf, **more):
        return [{"text": t, "box": tuple(b), "conf": conf, "line_num": 1, "block_num": 1, **more} for t, b in words]

    monkeypatch.setattr(ocr_engine, "_settled_words", lambda *_a, **_k: raw(careful, 45.0, review=True, settled=False))
    monkeypatch.setattr(ocr_engine, "generate_preprocess_candidates", lambda *_a: [("otsu_binary", page)])
    monkeypatch.setattr(ocr_engine, "_run_tesseract_tsv", lambda *_a, **_k: raw(candidate, 96.0))
    options = ocr_engine.OcrOptions(auto_detect_language=False, preprocess=PreprocessOptions(auto_orient=False))
    words, *_, chosen = ocr_engine._run_tesseract_multipass("tesseract", page, PreprocessResult(page, page), options)
    return words, chosen


@pytest.mark.parametrize("sign", ["", "-"])
def test_a_candidate_that_halves_an_amount_does_not_replace_it(monkeypatch, sign):
    words, chosen = multipass(
        monkeypatch, [(f"{sign}$12,345.67", WHOLE)], [(f"{sign}$12", LEFT), ("345.67", RIGHT)])
    assert chosen == "primary_gray"
    assert [(w["text"], w["settled"]) for w in words] == [(f"{sign}$12,345.67", False)]


def test_a_better_candidate_that_keeps_the_amount_whole_is_still_chosen(monkeypatch):
    words, chosen = multipass(monkeypatch, [("$12,345.67", WHOLE)], [("$12,345.67", WHOLE)])
    assert chosen == "otsu_binary"
    assert [w["text"] for w in words] == ["$12,345.67"]
