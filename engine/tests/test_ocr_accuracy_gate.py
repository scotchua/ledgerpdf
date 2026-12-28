"""The OCR accuracy gate must be able to fail. Each test damages one thing and expects a failure."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "ocr-accuracy"
sys.path.insert(0, str(TOOL))

import measure  # noqa: E402
from scoring import Word, failures, judge_amount, score_page, total  # noqa: E402

LIMITS = json.loads((TOOL / "limits.json").read_text(encoding="utf-8"))
GATE = {**LIMITS["scored"], **LIMITS["routes"]["page-reading"]}
CORPUS = measure.load_split("scored")


def perfect(page: dict) -> list[Word]:
    """What a flawless engine would return: every printed cell, tilted like the scan."""
    import math

    width, height = CORPUS["pageSize"]
    angle = math.radians(page["scan"]["skew"])
    out = []
    for cell in page["cells"]:
        x0, y0, x1, y1 = cell["box"]
        dx, dy = (x0 + x1) / 2 - width / 2, (y0 + y1) / 2 - height / 2
        x = (dx * math.cos(angle) + dy * math.sin(angle) + width / 2) / width
        y = (-dx * math.sin(angle) + dy * math.cos(angle) + height / 2) / height
        out.append(Word(cell["text"], (x - .001, y - .001, x + .001, y + .001)))
    return out


def gate(change=lambda page, words: words) -> tuple[dict, list[str]]:
    result = total([score_page(p, change(p, perfect(p)), CORPUS["pageSize"]) for p in CORPUS["pages"]])
    return result, failures(result, GATE)


def on_first_amount(edit):
    """Apply an edit to one printed figure of the first page only."""
    def change(page, words):
        if page is not CORPUS["pages"][0]:
            return words
        index = next(i for i, c in enumerate(page["cells"]) if "amount" in c and "," in c["text"])
        return words[:index] + edit(words[index]) + words[index + 1:]
    return change


def test_a_perfect_reading_passes():
    result, reasons = gate()
    assert reasons == []
    assert result["exact"] == result["amounts"] == GATE["amounts"] and result["characterEdits"] == 0


def test_one_wrong_digit_with_no_flag_fails():
    swap = str.maketrans("0123456789", "1234567890")
    result, reasons = gate(on_first_amount(lambda w: [Word(w.text.translate(swap), w.box)]))
    assert (result["digits_changed"], result["missed"]) == (1, 0)
    assert reasons == ["1 wrong amounts with no review flag, the limit is 0"]


def test_one_flipped_sign_with_no_flag_fails():
    result, reasons = gate(on_first_amount(lambda w: [Word(f"({w.text})", w.box)]))
    assert result["sign_flipped"] == 1
    assert reasons == ["1 wrong amounts with no review flag, the limit is 0"]


def test_one_invented_amount_with_no_flag_fails():
    result, reasons = gate(on_first_amount(lambda w: [w, Word("9,999.99", (.01, .01, .02, .02))]))
    assert result["invented"] == 1 and result["exact"] == GATE["amounts"]
    assert reasons == ["1 wrong amounts with no review flag, the limit is 0"]


def test_flagging_does_not_excuse_many_wrong_amounts():
    seen = []

    def change(page, words):
        for i, cell in enumerate(page["cells"]):
            if "amount" in cell and len(seen) < 6:
                seen.append(i)
                words[i] = Word("8" + words[i].text.lstrip("($-"), words[i].box, True)
        return words

    result, reasons = gate(change)
    assert result["unflaggedWrong"] == 0
    assert reasons == ["6 wrong amounts, the limit is 5"]


def test_flagging_everything_fails_where_flags_are_meant_to_be_rare():
    _result, reasons = gate(lambda _p, words: [Word(w.text, w.box, True) for w in words])
    assert reasons == [f"{GATE['amounts']} correct amounts flagged for review, the limit is 23"]


def test_missed_amounts_count_as_missed_and_fail():
    result, reasons = gate(lambda p, words: [w for c, w in zip(p["cells"], words) if c.get("amount", "")[-1:] != "7"])
    assert result["missed"] > 11 and result["wrong"] == 0
    assert any(r.startswith("exact amount accuracy") for r in reasons)


def test_an_empty_result_fails():
    result, reasons = gate(lambda _p, _w: [])
    assert result["missed"] == GATE["amounts"] and result["characterAccuracy"] == 0
    assert len(reasons) == 3


def test_one_blank_page_fails_even_when_the_average_looks_fine():
    _result, reasons = gate(lambda p, words: [] if p is CORPUS["pages"][-1] else words)
    assert any(r.startswith("worst page") for r in reasons)


def test_corrupted_text_fails():
    _result, reasons = gate(lambda _p, words: [Word(w.text.replace("e", "c"), w.box) for w in words])
    assert any(r.startswith("character accuracy") for r in reasons)


def test_a_right_amount_in_the_wrong_row_is_wrong():
    page = CORPUS["pages"][0]
    rows = [i for i, c in enumerate(page["cells"]) if "amount" in c]
    words = perfect(page)
    a, b = rows[0], next(i for i in rows if page["cells"][i]["amount"].lstrip("-") != page["cells"][rows[0]]["amount"].lstrip("-"))
    words[a], words[b] = Word(words[b].text, words[a].box), Word(words[a].text, words[b].box)
    assert score_page(page, words, CORPUS["pageSize"])["digits_changed"] == 2


@pytest.mark.parametrize("read, outcome", [
    ("(1,234.56)", "exact"), ("-1,234.56", "exact"), ("1,234.56-", "exact"), ("1,234.56", "sign_flipped"),
    ("(1,234.58)", "digits_changed"), ("(1,234)", "digits_changed"), ("(1,234.5\u0105", "garbled"), ("", "missed"),
])
def test_how_one_printed_negative_is_judged(read, outcome):
    from decimal import Decimal

    words = [Word(read, (0, 0, .1, .1))] if read else []
    assert judge_amount(Decimal("-1234.56"), words)[0] == outcome


def test_a_page_graded_twice_or_left_out_fails():
    pages = [score_page(p, perfect(p), CORPUS["pageSize"]) for p in CORPUS["pages"][1:]]
    assert failures(total(pages), GATE)[0].startswith("graded ")


def run_main(monkeypatch, capsys, reader) -> tuple[int, str]:
    monkeypatch.setattr(measure, "read_page", reader)
    monkeypatch.setattr(measure.measure, "__kwdefaults__", {**measure.measure.__kwdefaults__, "reader": reader})
    code = measure.main([])
    return code, capsys.readouterr().err


def test_the_command_exits_zero_only_for_a_good_reading(monkeypatch, capsys):
    assert run_main(monkeypatch, capsys, lambda page, _run, _engine: perfect(page))[0] == 0
    code, err = run_main(monkeypatch, capsys, lambda page, _run, _engine: [])
    assert code == 1 and "exact amount accuracy" in err


def test_a_missing_ocr_engine_fails_instead_of_skipping(monkeypatch, capsys):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setitem(measure.FORCED, "none", "no-such-engine")
    page = CORPUS["pages"][0]
    with pytest.raises(measure.MeasurementError, match="no OCR backend"):
        measure.read_page(page, "page-reading:none", None)
    with pytest.raises(measure.MeasurementError, match="UNKNOWN_OCR_BACKEND"):
        measure.read_page(page, "scan-review:none", None)

    def absent(*_args):
        raise measure.MeasurementError("no OCR backend")

    code, err = run_main(monkeypatch, capsys, absent)
    assert code == 1 and "no measurement" in err


def test_another_engine_answering_is_a_failure(monkeypatch):
    page = CORPUS["pages"][0]
    answer = {"text": {"pages": [{"source": "ocr", "ocr_engine": "tesseract", "words": []}]}}
    monkeypatch.setattr(measure, "ask_engine", lambda *_: answer)
    with pytest.raises(measure.MeasurementError, match="was read with"):
        measure.read_page(page, "page-reading:macos-vision", None)


@pytest.mark.parametrize("damage", ["page", "labels", "missing"])
def test_a_changed_corpus_is_refused(tmp_path, damage):
    copy = tmp_path / "scored"
    shutil.copytree(TOOL / "corpus" / "scored", copy)
    page = copy / f"{CORPUS['pages'][0]['id']}.pdf"
    if damage == "page":
        page.write_bytes(page.read_bytes() + b"\n")
    elif damage == "missing":
        page.unlink()
    else:
        labels = copy / "labels.json"
        labels.write_text(labels.read_text(encoding="utf-8").replace("Total", "Totai", 1), encoding="utf-8")
    with pytest.raises(measure.MeasurementError):
        measure.load_split("scored", copy)


def test_tuning_and_scored_pages_are_separate():
    for split in ("tuning", "tuning-2", "tuning-3", "tuning-4"):
        tuning = measure.load_split(split)
        for key in ("id", "sha256"):
            assert not {p[key] for p in tuning["pages"]} & {p[key] for p in CORPUS["pages"]}
