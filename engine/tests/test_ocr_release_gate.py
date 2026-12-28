"""The release criterion and --strict, on made-up totals. No OCR engine or scored page is read."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "ocr-accuracy"
sys.path.insert(0, str(TOOL))

import measure  # noqa: E402

LIMITS = json.loads((TOOL / "limits.json").read_text(encoding="utf-8"))
RUNS = ["page-reading:macos-vision", "scan-review:macos-vision+tesseract", "scan-review:vision-only"]
PAGE, SCAN, SCAN_ALONE = RUNS
MODES = [(), ("--strict",)]


def reading(*, amounts=1170, digits=0, sign=0, missed=0, invented=0, unflagged=0, needless=0,
            characters=1.0, worst=1.0, problems=()) -> dict:
    """One run's result in the shape measure.measure returns. Everything not named is perfect."""
    exact = amounts - digits - sign - missed
    return {
        "seconds": 0.0,
        "pages": [{"problems": list(problems)}],
        "total": {
            "amounts": amounts, "characters": 24669, "exact": exact, "digits_changed": digits, "sign_flipped": sign,
            "garbled": 0, "missed": missed, "invented": invented, "wrong": digits + sign + invented,
            "unflaggedWrong": unflagged, "needlessFlags": needless, "amountAccuracy": exact / amounts,
            "characterAccuracy": characters, "worstPageCharacterAccuracy": worst,
        },
    }


@pytest.fixture
def command(monkeypatch, capsys):
    """Run the command with the given result for each named run; the others read perfectly."""
    def run(readings=None, *argv):
        calls = []

        def fake(_corpus, name, *, engine=None):
            calls.append((name, engine))
            result = (readings or {}).get(name, reading())
            if isinstance(result, Exception):
                raise result
            return {"run": name, **result}

        monkeypatch.setattr(measure, "PLATFORM_RUNS", dict.fromkeys(("darwin", "linux", "win32"), RUNS))
        monkeypatch.setattr(measure, "load_split", lambda _split: {"pages": [{}] * 24})
        monkeypatch.setattr(measure, "measure", fake)
        code = measure.main(list(argv))
        said = capsys.readouterr()
        return code, said.out, said.err, calls
    return run


def test_the_baseline_belongs_to_the_pinned_pages_and_the_goals_are_unchanged():
    assert (measure.ACROBAT_EXACT, measure.ACROBAT_AMOUNTS) == (1115, 1170)
    # New scored pages need a new Acrobat count. Do not just update this hash.
    assert LIMITS["labelsSha256"]["scored"] == "a597b5228d5791b4d06c36c6a9d038fa887ac601cc5b1cffd743670bd3fde1f7"
    assert LIMITS["scored"] == {
        "amounts": 1170, "characters": 24669, "characterAccuracy": 0.99, "worstPageCharacterAccuracy": 0.95,
        "amountAccuracy": 0.99, "wrong": 5, "unflaggedWrong": 0,
    }
    assert LIMITS["routes"] == {"page-reading": {"needlessFlags": 23}, "scan-review": {}}


@pytest.mark.parametrize("run", RUNS)
def test_each_route_passes_at_1115_exact_and_fails_at_1114(command, run):
    code, out, err, _ = command({run: reading(missed=55)})
    assert (code, err) == (0, "")
    assert f"GOAL MISSED {run}: exact amount accuracy 95.2991% is below 99.0000%" in out

    # The other two routes are perfect, so an average would pass.
    code, out, err, _ = command({run: reading(missed=56)})
    assert code == 1
    assert err == f"FAILED {run}: exact amount accuracy 1114 of 1170 amounts, a release needs at least 1115 of 1170\n"
    assert f"GOAL MISSED {run}: " in out and "OCR accuracy passed" not in out


def test_a_release_pass_still_reports_every_miss_and_strict_fails_on_them(command):
    problem = {"page": "bank-p", "outcome": "sign_flipped", "printed": "(10.00)", "read": "10.00", "flagged": False}
    readings = {PAGE: reading(digits=4, sign=3, unflagged=2, problems=[problem]), SCAN: reading(invented=6)}
    goals = [
        f"{PAGE}: 7 wrong amounts, the limit is 5",
        f"{PAGE}: 2 wrong amounts with no review flag, the limit is 0",
        f"{SCAN}: 6 wrong amounts, the limit is 5",
    ]

    code, out, err, _ = command(readings)
    assert (code, err) == (0, "")
    assert [line for line in out.splitlines() if line.startswith("GOAL MISSED")] == [f"GOAL MISSED {g}" for g in goals]
    assert "OCR accuracy passed, release criterion: 3 runs over 24 pages" in out and "3 stricter goals missed" in out
    release_out = out

    code, out, err, _ = command(readings, "--strict")
    assert code == 1
    assert err.splitlines() == [f"FAILED strict goal, {g}" for g in goals]
    assert "OCR accuracy passed" not in out

    for text in (release_out, out):
        assert "wrong 7 (digits 4, sign 3, invented 0), wrong with no review flag 2" in text
        assert "bank-p: sign_flipped, printed '(10.00)', read '10.00', not flagged" in text


def test_strict_passes_exactly_at_its_goals_and_fails_one_past_each(command):
    # 1159 of 1170 is the lowest count at or above 99 percent.
    code, out, err, _ = command({PAGE: reading(digits=5, missed=6)}, "--strict")
    assert (code, err) == (0, "") and "release criterion and every stricter goal" in out
    for past in (reading(missed=12), reading(digits=6), reading(digits=1, unflagged=1)):
        assert command({PAGE: past})[0] == 0
        assert command({PAGE: past}, "--strict")[0] == 1


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("damaged, reason", [
    (reading(characters=.9899), "character accuracy 98.9900% is below 99.0000%"),
    (reading(worst=.9499), "worst page character accuracy 94.9900% is below 95.0000%"),
    # Stray words count as edits, so character accuracy can fall below zero.
    (reading(characters=-.5), "character accuracy -50.0000% is below 99.0000%"),
    (reading(worst=-.5), "worst page character accuracy -50.0000% is below 95.0000%"),
])
def test_a_character_shortfall_is_reported_and_fails_only_strict(command, run, damaged, reason):
    code, out, err, _ = command({run: damaged})
    assert (code, err) == (0, "")
    assert f"GOAL MISSED {run}: {reason}\n" in out and "1 stricter goals missed" in out
    assert f"{run}: characters {damaged['total']['characterAccuracy']:.3%}" in out
    assert f"(worst page {damaged['total']['worstPageCharacterAccuracy']:.3%})" in out

    code, out, err, _ = command({run: damaged}, "--strict")
    assert code == 1
    assert err == f"FAILED strict goal, {run}: {reason}\n"
    assert f"GOAL MISSED {run}: {reason}\n" in out and "OCR accuracy passed" not in out


def test_strict_passes_exactly_at_the_character_goals(command):
    code, out, err, _ = command({PAGE: reading(characters=.99, worst=.95)}, "--strict")
    assert (code, err) == (0, "") and "GOAL MISSED" not in out


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("key", ["amounts", "characters"])
@pytest.mark.parametrize("change", [-1, 1, None])
def test_a_wrong_or_absent_count_cannot_pass(command, mode, run, key, change):
    damaged = reading()
    if change is None:
        del damaged["total"][key]
    else:
        damaged["total"][key] += change
    # describe() prints the amount count, so an absent one stops the run even earlier.
    code, out, err, _ = command({run: damaged}, *mode)
    assert code == 1 and "OCR accuracy passed" not in out
    if change is None:
        assert f"FAILED no measurement: KeyError: '{key}'" in err
    else:
        assert f"FAILED {run}: graded " in err


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("damaged, reason", [
    (reading(needless=24), "24 correct amounts flagged for review, the limit is 23"),
    (reading(amounts=1169), "graded 1169 amounts and 24669 characters"),
    (reading(amounts=1171), "graded 1171 amounts and 24669 characters"),
])
def test_the_other_checks_block_in_both_modes(command, mode, damaged, reason):
    code, _out, err, _ = command({PAGE: damaged}, *mode)
    assert code == 1 and f"FAILED {PAGE}: {reason}" in err


def test_needless_flags_have_no_limit_in_scan_review(command):
    assert command({SCAN: reading(needless=755)}, "--strict")[0] == 0


@pytest.mark.parametrize("mode", [*MODES, ("--report-only",)])
def test_a_measurement_error_fails_every_mode_and_keeps_earlier_misses(command, mode):
    readings = {PAGE: reading(digits=1, unflagged=1), SCAN: measure.MeasurementError("no OCR backend")}
    code, out, err, _ = command(readings, *mode)
    assert code == 1
    assert "FAILED no measurement: MeasurementError: no OCR backend" in err
    assert f"GOAL MISSED {PAGE}: 1 wrong amounts with no review flag, the limit is 0" in out
    assert "OCR accuracy passed" not in out


@pytest.mark.parametrize("mode", MODES)
def test_source_and_package_measure_every_route(command, mode):
    assert command(None, *mode)[3] == [(run, None) for run in RUNS]
    assert command(None, "--engine", "packaged", *mode)[3] == [(run, "packaged") for run in RUNS]
    assert command({SCAN_ALONE: reading(missed=56)}, "--engine", "packaged", *mode)[0] == 1


def test_leaving_out_a_route_is_never_called_a_release_result(command):
    _code, out, _err, _ = command(None, "--run", PAGE)
    assert f"Not a release result: --run left out {SCAN}, {SCAN_ALONE}" in out
    assert "Not a release result" not in command()[1]


def test_strict_cannot_be_combined_with_report_only(command):
    with pytest.raises(SystemExit) as stopped:
        command(None, "--strict", "--report-only")
    assert stopped.value.code == 2
