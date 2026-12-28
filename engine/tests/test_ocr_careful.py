"""Repeated reading: agreement settles a figure, disagreement marks it for review."""
from __future__ import annotations

from PIL import Image, ImageDraw
import numpy as np
import pytest

from workpaper_engine import ocr, ocr_careful, ocr_vision
from workpaper_engine.ocr_careful import Reading, read_page, without_ruled_lines

PLAN = (Reading(300, "page"), Reading(240, "block"), Reading(200, "block"))
SPOT = [.5, .5, .6, .52]


def word(text, box=SPOT, conf=90.0):
    return {"t": text, "box": list(box), "conf": conf}


def reading(passes, close_ups=(), **traits):
    """An engine that answers each full-page pass by its image width, then the close-ups in order."""
    page = Image.new("L", (600, 800), 255)
    by_width = dict(zip((600, 480, 400), passes))
    later = iter(close_ups)

    def read(image, layout):
        if layout == "line":
            text = next(later, "")
            return [word(text)] if text else []
        return [dict(w) for w in by_width[image.width]]

    return read_page(page, 300, read, PLAN, **traits)


def test_a_majority_settles_a_figure():
    out = reading([[word("$22,740")], [word("522,740")], [word("522,740")]], ["522,740", "522,740"])
    assert [w["t"] for w in out] == ["522,740"]


def test_a_competing_amount_is_still_marked_for_review():
    out = reading([[word("22,740")], [word("522,740")], [word("522,740")]])
    assert (out[0]["t"], out[0]["review"], out[0]["conf"]) == ("522,740", True, 45.0)


def test_full_agreement_is_not_marked_and_needs_no_close_up():
    out = reading([[word("1,234.56-")]] * 3, ["9.99"] * 4)
    assert out == [word("1,234.56-")]


def test_a_lost_sign_is_never_settled_quietly():
    out = reading([[word("6,727.22")], [word("6,727.22")], [word("-6,727.22")]])
    assert out[0]["review"] is True


def test_accented_letters_are_damage_and_close_ups_repair_them():
    broken = [[word("570,06\u0105\u0142")]] * 3
    assert [(w["t"], w.get("review")) for w in reading(broken, ["570,069", "570,069"])] == [("570,069", None)]
    unread = reading(broken)
    assert unread[0]["t"] == "570,06\u0105\u0142" and unread[0]["review"] is True


def test_one_pass_losing_a_mark_is_not_a_competing_amount():
    out = reading([[word("-1,141.01")], [word("1,141.01")], [word("-1,141.01")]], ["-1,141.01"])
    assert [(w["t"], w.get("review")) for w in out] == [("-1,141.01", None)]
    twice = reading([[word("-1,141.01")], [word("1,141.01")], [word("-1,141.01")]], ["-1,141.01", "1,141.01"])
    assert twice[0]["review"] is True


@pytest.mark.parametrize("read, meant", [("43.045.30", "43,045.30"), ("(1.234.567.89)", "(1,234,567.89)"), ("414:98", "414.98")])
def test_punctuation_with_one_possible_meaning_is_repaired(read, meant):
    assert reading([[word(read)]] * 3) == [word(meant)]


@pytest.mark.parametrize("text", ["49.761", ".3,429", "2024.", "2.0", "4:15"])
def test_ambiguous_punctuation_is_not_repaired(text):
    out = reading([[word(text)]] * 3)
    assert out[0]["t"] == text and (out[0].get("review") is True or text == "4:15")


def test_a_stray_mark_goes_when_close_ups_do_not_see_it():
    assert [(w["t"], w.get("review")) for w in reading([[word(".3,429")]] * 3, ["3,429", "3,429"])] == [("3,429", None)]


def test_a_five_read_as_a_dollar_sign_is_restored_and_marked_until_two_readings_show_it():
    passes = [[word("$44.99")], [word("$44.99")], [word("544.99")]]
    once = reading(passes, fives_as_dollars=True)
    assert (once[0]["t"], once[0]["review"]) == ("544.99", True)
    twice = reading(passes, ["544.99"], fives_as_dollars=True)
    assert (twice[0]["t"], twice[0].get("review")) == ("544.99", None)
    unsure = reading(passes, ["544.99"])  # an engine that errs both ways
    assert unsure[0]["review"] is True


def test_a_figure_only_one_pass_saw_is_kept_and_marked():
    out = reading([[], [word("450.41")], []])
    assert (out[0]["t"], out[0]["review"]) == ("450.41", True)


def test_a_figure_split_at_its_comma_is_one_figure():
    pieces = [word("17,", (.5, .5, .52, .52)), word("370.33-", (.525, .5, .6, .52))]
    out = reading([pieces, pieces, []])
    assert [w["t"] for w in out] == ["17,370.33-"]
    assert out[0]["box"] == [.5, .5, .6, .52]


def test_a_figure_that_lost_its_comma_needs_a_close_up_to_be_joined():
    pieces = [word("$35", (.5, .5, .53, .52)), word("086.75", (.545, .5, .6, .52))]
    assert [w["t"] for w in reading([pieces] * 3, ["$35,086.75", "$35,086.75"])] == ["$35,086.75"]
    apart = reading([pieces] * 3, ["$35086.75", "$35086.75"])
    assert [(w["t"], w["review"]) for w in apart] == [("$35", True), ("086.75", True)]


def test_neighbouring_columns_stay_apart():
    row = [word("1,234.00", (.5, .5, .56, .52)), word("500.00", (.7, .5, .76, .52))]
    assert [w["t"] for w in reading([row] * 3)] == ["1,234.00", "500.00"]


def test_ruled_lines_go_and_large_letters_stay():
    page = Image.new("L", (2550, 3300), 250)
    draw = ImageDraw.Draw(page)
    draw.line((200, 500, 2300, 500), fill=20, width=4)
    draw.line((200, 500, 200, 1500), fill=20, width=4)
    draw.rectangle((600, 800, 614, 890), fill=20)  # a letter stem 0.3 inch tall
    clean = np.asarray(without_ruled_lines(page, 300))
    assert clean[495:506, 300:2200].min() > 200 and clean[600:1400, 195:206].min() > 200
    assert clean[850, 607] == 20


def test_specks_go_and_decimal_points_stay():
    page = Image.new("L", (1200, 600), 250)
    draw = ImageDraw.Draw(page)
    draw.rectangle((300, 300, 320, 330), fill=20)
    draw.rectangle((328, 326, 331, 330), fill=20)  # the point after a digit
    draw.rectangle((900, 100, 902, 102), fill=20)  # a speck on empty paper
    clean = np.asarray(ocr_careful.without_specks(page, 300))
    assert clean[328, 329] == 20 and clean[310, 310] == 20 and clean[101, 901] == 250


@pytest.mark.parametrize("one_pass, plan", [("_tesseract_pass", ocr_careful.TESSERACT_PLAN)])
def test_a_failing_engine_reports_its_reason(monkeypatch, tmp_path, one_pass, plan):
    png = tmp_path / "page.png"
    Image.new("L", (300, 300), 255).save(png)
    monkeypatch.setattr(ocr, one_pass, lambda *_: ([], "OCR timed out"))
    assert ocr._tesseract_read(str(png)) == ([], "OCR timed out")


def test_vision_tries_again_after_a_passing_failure_and_reports_a_lasting_one(monkeypatch):
    monkeypatch.setattr(ocr_vision.time, "sleep", lambda _seconds: None)
    answers = iter([([], "Vision failed: busy"), ([word("1.00")], None)])
    monkeypatch.setattr(ocr_vision, "_read", lambda _png: next(answers))
    assert ocr_vision.read("page.png") == ([word("1.00")], None)
    monkeypatch.setattr(ocr_vision, "_read", lambda _png: ([], "Vision failed: broken"))
    assert ocr_vision.read("page.png") == ([], "Vision failed: broken")


def test_scan_review_prefers_the_engine_that_settled_a_figure():
    from workpaper_engine.document_intelligence.ocr_engine import _settled_by_another_backend

    box = [.5, .5, .6, .52]
    doubtful = {"text": "217.82", "box": box, "settled": False}
    vision = [{"text": "117.82", "box": box, "settled": True}]
    assert _settled_by_another_backend(doubtful, "tesseract", [("macos-vision", vision)]) == "117.82"
    assert _settled_by_another_backend({**doubtful, "settled": True}, "tesseract", [("macos-vision", vision)]) is None
    assert _settled_by_another_backend(doubtful, "tesseract", [("macos-vision", [{**vision[0], "settled": False}])]) is None
    assert _settled_by_another_backend(doubtful, "tesseract", [("macos-vision", [{**vision[0], "box": [.1, .1, .2, .12]}])]) is None


def test_a_quote_mark_on_the_page_does_not_swallow_the_rows_after_it(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from workpaper_engine.document_intelligence import ocr_engine

    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [f"5\t1\t1\t1\t{n}\t1\t10\t{n * 40}\t50\t20\t95.0\t{text}" for n, text in enumerate(('"', "1,234.56", "78.90"), 1)]
    done = SimpleNamespace(returncode=0, stdout="\n".join([head, *rows]) + "\n", stderr="")
    monkeypatch.setattr(ocr, "_tesseract_exe", lambda: "tesseract")
    monkeypatch.setattr(ocr.subprocess, "run", lambda *_a, **_k: done)
    png = tmp_path / "page.png"
    page = Image.new("L", (300, 300), 255)
    page.save(png)
    want = ['"', "1,234.56", "78.90"]
    assert [w["t"] for w in ocr._tesseract_pass(str(png))[0]] == want
    assert [w["text"] for w in ocr_engine._run_tesseract_tsv("tesseract", page, lang="eng", psm=6)] == want
