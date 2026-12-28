#!/usr/bin/env python3
"""Measure OCR accuracy through the app's own engine and fail when it falls short.

    python tools/ocr-accuracy/measure.py                     the release gate for this platform
    python tools/ocr-accuracy/measure.py --engine <file>     the same gate on a packaged engine
    python tools/ocr-accuracy/measure.py --strict            also fail on any missed stricter goal
    python tools/ocr-accuracy/measure.py --split tuning --report-only

Each page goes to the engine as the desktop app sends it: one JSON command on
standard input, one JSON answer on standard output. See README.md for what is
measured and why the limits are what they are.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "engine"
for folder in (HERE, ENGINE):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from scoring import Word, failures, score_page, total  # noqa: E402

# The two ways the app reads a scan. "page-reading" feeds find, saved searchable
# copies and connected agents. "scan-review" feeds the document review panel.
# A bare engine name is what that platform uses by itself. "vision-only" is a
# Mac without Tesseract, which is how most Macs are set up.
PLATFORM_RUNS = {
    "darwin": ["page-reading:macos-vision", "scan-review:macos-vision+tesseract", "scan-review:vision-only"],
    "linux": ["page-reading:tesseract", "scan-review:tesseract"],
    "win32": ["page-reading:tesseract", "scan-review:tesseract"],
}
EXTRA_RUNS = {"darwin": ["page-reading:tesseract-only", "scan-review:tesseract-only"]}
FORCED = {"vision-only": "macos-vision", "tesseract-only": "tesseract"}

# The release criterion: every run reads at least as many scored amounts exactly,
# sign included, as the saved Acrobat 26 Mac OCR of the same 24 pages. Whole
# counts, never a rounded percentage. The counts belong to those pages only.
ACROBAT_EXACT, ACROBAT_AMOUNTS = 1115, 1170
# The limits.json entries that are goals, each set to a value nothing can miss.
# Goals are always reported and fail the command only with --strict.
# Character accuracy can fall below zero, so its stand-in is minus infinity.
WITHOUT_GOALS = {
    "characterAccuracy": -math.inf, "worstPageCharacterAccuracy": -math.inf,
    "amountAccuracy": 0.0, "wrong": math.inf, "unflaggedWrong": math.inf,
}


class MeasurementError(RuntimeError):
    """The measurement could not be made. That is a failure, never a skip."""


def load_split(split: str, folder: Path | None = None) -> dict:
    """Read the labels and prove every page file is the one the labels describe."""
    folder = folder or HERE / "corpus" / split
    labels = (folder / "labels.json").read_bytes().replace(b"\r\n", b"\n")
    pinned = json.loads((HERE / "limits.json").read_text(encoding="utf-8"))["labelsSha256"][split]
    if sha256(labels).hexdigest() != pinned:
        raise MeasurementError(f"the {split} labels do not match the pinned hash in limits.json")
    corpus = json.loads(labels)
    listed = {f"{page['id']}.pdf" for page in corpus["pages"]}
    present = {p.name for p in folder.glob("*.pdf")}
    if listed != present:
        raise MeasurementError(f"the {split} pages differ from the labels: {sorted(listed ^ present)}")
    for page in corpus["pages"]:
        page["path"] = str(folder / f"{page['id']}.pdf")
        if sha256(Path(page["path"]).read_bytes()).hexdigest() != page["sha256"]:
            raise MeasurementError(f"{page['id']}.pdf does not match its labeled hash")
    return corpus


def ask_engine(command: dict, engine: str | None, forced: str | None) -> dict:
    env = dict(os.environ)
    env.pop("WPT_OCR_ENGINE", None)
    if forced:
        env["WPT_OCR_ENGINE"] = forced
    if engine:
        argv = [engine]
    else:
        # The shipped engine leaves OpenCV out, so measure without it.
        argv = [sys.executable, "-m", "workpaper_engine.cli"]
        env["LEDGERPDF_NO_OPENCV"] = "1"
        env["PYTHONPATH"] = str(ENGINE)
    done = subprocess.run(argv, input=json.dumps(command).encode(), capture_output=True, env=env, timeout=300)
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:
        raise MeasurementError(f"the engine gave no answer: {done.stderr.decode(errors='replace')[-400:]}") from exc
    if not answer.get("ok"):
        raise MeasurementError(f"the engine refused the page: {json.dumps(answer)[:400]}")
    return answer


def read_page(page: dict, run: str, engine: str | None) -> list[Word]:
    route, expected = run.split(":")
    forced = FORCED.get(expected)
    if route == "page-reading":
        answer = ask_engine({"cmd": "text", "path": page["path"], "pages": [0], "ocr": True}, engine, forced)
        result = answer["text"]["pages"][0]
        used = [result.get("ocr_engine")]
        if result["source"] != "ocr" or result.get("ocr_error"):
            raise MeasurementError(f"{page['id']} was not read by OCR: {result.get('ocr_error') or result['source']}")
        words = [Word(w["t"], tuple(w["box"]), bool(w.get("review"))) for w in result["words"]]
    else:
        command = {
            "cmd": "docintel_invoke", "tool": "document_ocr_run", "approved_files": [page["path"]],
            "args": {"path": page["path"], "expected_sha256": page["sha256"], "pages": [0]},
        }
        result = ask_engine(command, engine, forced)["result"]["result"]["pages"]["items"][0]
        used = result["attemptedBackends"]
        words = [Word(w["text"], tuple(w["box"]), w["suspicious"]) for w in result["words"]]
    wanted = [forced] if forced else expected.split("+")
    if used != wanted:
        raise MeasurementError(f"{page['id']} was read with {used}, but this run measures {wanted}")
    return words


def measure(corpus: dict, run: str, *, engine: str | None = None, reader=read_page, workers: int | None = None) -> dict:
    started = time.monotonic()
    with ThreadPoolExecutor(workers or max(2, (os.cpu_count() or 2) // 2)) as pool:
        words = list(pool.map(lambda page: reader(page, run, engine), corpus["pages"]))
    pages = [score_page(page, found, corpus["pageSize"]) for page, found in zip(corpus["pages"], words)]
    return {"run": run, "seconds": round(time.monotonic() - started, 1), "total": total(pages), "pages": pages}


def judge(result: dict, limits: dict) -> tuple[list[str], list[str]]:
    """Return (reasons this run blocks a release, stricter goals this run missed)."""
    blocking = failures(result, {**limits, **WITHOUT_GOALS})
    goals = [reason for reason in failures(result, limits) if reason not in blocking]
    if result["exact"] < ACROBAT_EXACT or result["amounts"] != ACROBAT_AMOUNTS:
        blocking.append(
            f"exact amount accuracy {result['exact']} of {result['amounts']} amounts, "
            f"a release needs at least {ACROBAT_EXACT} of {ACROBAT_AMOUNTS}"
        )
    return blocking, goals


def describe(result: dict) -> str:
    t = result["total"]
    return (
        f"{result['run']}: characters {t['characterAccuracy']:.3%} (worst page {t['worstPageCharacterAccuracy']:.3%}), "
        f"amounts {t['exact']}/{t['amounts']} = {t['amountAccuracy']:.3%}\n"
        f"  wrong {t['wrong']} (digits {t['digits_changed']}, sign {t['sign_flipped']}, invented {t['invented']}), "
        f"wrong with no review flag {t['unflaggedWrong']}, garbled {t['garbled']}, missed {t['missed']}, correct but flagged {t['needlessFlags']}, {result['seconds']} s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=("scored", "tuning", "tuning-2", "tuning-3", "tuning-4"), default="scored")
    parser.add_argument("--engine", help="a packaged workpaper-engine to measure instead of the source")
    parser.add_argument("--run", action="append", help="measure only this route:engine; repeatable, never used by the gate")
    parser.add_argument("--report-only", action="store_true", help="print results without applying the limits")
    parser.add_argument("--strict", action="store_true", help="also fail when a stricter goal is missed")
    parser.add_argument("--json", type=Path, help="also write the full result here")
    options = parser.parse_args(argv)
    if options.strict and options.report_only:
        parser.error("--strict applies limits and --report-only does not; choose one")
    if options.split != "scored" and not options.report_only:
        parser.error("limits apply only to the scored pages; add --report-only")

    platform = "linux" if sys.platform.startswith("linux") else sys.platform
    known = PLATFORM_RUNS.get(platform, []) + EXTRA_RUNS.get(platform, [])
    runs = options.run or PLATFORM_RUNS.get(platform, [])
    if not runs or any(run not in known for run in runs):
        parser.error(f"no such run on {platform}; choose from {known}")

    limits = json.loads((HERE / "limits.json").read_text(encoding="utf-8"))
    results, problems, missed_goals = [], [], []
    try:
        corpus = load_split(options.split)
        for run in runs:
            result = measure(corpus, run, engine=options.engine)
            results.append(result)
            print(describe(result), flush=True)
            for problem in (p for page in result["pages"] for p in page["problems"]):
                mark = "flagged" if problem["flagged"] else "not flagged"
                print(f"    {problem['page']}: {problem['outcome']}, printed {problem['printed']!r}, read {problem['read']!r}, {mark}")
            blocking, goals = judge(result["total"], {**limits["scored"], **limits["routes"][run.split(":")[0]]})
            problems += [f"{run}: {reason}" for reason in blocking]
            missed_goals += [f"{run}: {reason}" for reason in goals]
    except (MeasurementError, OSError, subprocess.TimeoutExpired, KeyError, IndexError, TypeError) as exc:
        problems.append(f"no measurement: {type(exc).__name__}: {exc}")
        options.report_only = False
    if options.json:
        options.json.write_text(json.dumps(results, indent=1), encoding="utf-8")
    left_out = [run for run in PLATFORM_RUNS.get(platform, []) if run not in runs]
    if left_out:
        print(f"Not a release result: --run left out {', '.join(left_out)}")
    if options.report_only:
        return 0
    for goal in missed_goals:
        print(f"GOAL MISSED {goal}", flush=True)
    if options.strict:
        problems += [f"strict goal, {goal}" for goal in missed_goals]
    for problem in problems:
        print(f"FAILED {problem}", file=sys.stderr)
    if not problems:
        mode = "release criterion and every stricter goal" if options.strict else "release criterion"
        print(
            f"OCR accuracy passed, {mode}: {len(results)} runs over {len(corpus['pages'])} pages, "
            f"each at least {ACROBAT_EXACT} of {ACROBAT_AMOUNTS} amounts exact, {len(missed_goals)} stricter goals missed"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
