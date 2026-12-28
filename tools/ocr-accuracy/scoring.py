"""Score OCR words against the labeled pages. README.md defines every measure.

This module never imports the app's OCR code. It borrows one thing from the
app, the parser that turns a token into a number, and only to make the grading
stricter: whatever the app would accept as a number counts as a number here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import math
import re

# A cleanly printed figure: optional dollar sign, whole or correctly grouped
# digits, optional cents and one complete negative mark.
_PLAIN = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?"
_CLEAN = re.compile(
    rf"^(?:\$?(?P<plain>{_PLAIN})|\(\$?(?P<parens>{_PLAIN})\)|-\$?(?P<lead>{_PLAIN})|\$-(?P<inner>{_PLAIN})"
    rf"|\$?(?P<trail>{_PLAIN})-)$"
)
_MONEY_SHAPE = re.compile(r"[$(]?\d.*[.,)]\d*|\$\d|\(\d+\)|^-\d|\d-$")
OUTCOMES = ("exact", "sign_flipped", "digits_changed", "garbled", "missed")
WRONG = ("sign_flipped", "digits_changed")


@dataclass(frozen=True)
class Word:
    """One OCR word: text, page box in 0..1 from the top left, and whether the app marked it for review."""

    text: str
    box: tuple[float, float, float, float]
    flagged: bool = False


def clean_amount(text: str) -> Decimal | None:
    """The value of a well-formed figure, or None. Unicode minus signs count as a hyphen."""
    match = _CLEAN.match(text.strip().replace("\u2212", "-"))
    if not match:
        return None
    digits = next(v for v in match.groups() if v is not None).replace(",", "")
    value = Decimal(digits)
    return value if match.group("plain") else -value


def usable_amount(text: str) -> Decimal | None:
    """What a user or the app would take this token to be worth, or None if it plainly is not a number."""
    value = clean_amount(text)
    if value is not None:
        return value
    from workpaper_engine.document_intelligence.ocr_evaluation import normalize_financial_token

    try:
        return normalize_financial_token(text)["decimal"]
    except (InvalidOperation, ValueError):
        return None


def edit_distance(expected: str, actual: str) -> int:
    row = list(range(len(actual) + 1))
    for i, want in enumerate(expected, start=1):
        previous, row[0] = row[0], i
        for j, got in enumerate(actual, start=1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (want != got))
    return row[-1]


def _place(words: list[Word], cells: list[dict], page_size: list[float], skew: float) -> tuple[list[list[Word]], list[Word]]:
    """Give each OCR word to the printed cell it sits on, after undoing the known page tilt."""
    width, height = page_size
    angle = math.radians(skew)
    cos, sin = math.cos(angle), math.sin(angle)
    placed: list[list[tuple[float, Word]]] = [[] for _ in cells]
    strays = []
    for word in words:
        dx = (word.box[0] + word.box[2]) / 2 * width - width / 2
        dy = (word.box[1] + word.box[3]) / 2 * height - height / 2
        x = dx * cos - dy * sin + width / 2
        y = dx * sin + dy * cos + height / 2
        best, best_distance = None, None
        for index, cell in enumerate(cells):
            x0, y0, x1, y1 = cell["box"]
            if x0 - 4 <= x <= x1 + 4 and y0 - 2 <= y <= y1 + 2:
                distance = abs(y - (y0 + y1) / 2) + max(x0 - x, x - x1, 0)
                if best_distance is None or distance < best_distance:
                    best, best_distance = index, distance
        if best is None:
            strays.append(word)
        else:
            placed[best].append((x, word))
    return [[w for _, w in sorted(group, key=lambda item: item[0])] for group in placed], strays


def judge_amount(truth: Decimal, words: list[Word]) -> tuple[str, str, bool]:
    """Return (outcome, what OCR said, whether the app flagged it) for one printed figure."""
    numeric = [w for w in words if any(ch.isdigit() for ch in w.text)]
    said = " ".join(w.text for w in words)
    flagged = any(w.flagged for w in words)
    if not numeric:
        return "missed", said, flagged
    if len(numeric) > 1:
        # A figure broken into pieces hands the user a different number.
        pieces = [w for w in numeric if usable_amount(w.text) is not None]
        unflagged = [w for w in pieces if not w.flagged]
        return ("digits_changed" if pieces else "garbled"), said, flagged and not unflagged
    word = numeric[0]
    value = usable_amount(word.text)
    if value is None:
        return "garbled", said, word.flagged
    if value == truth:
        return ("exact" if clean_amount(word.text) is not None else "garbled"), said, word.flagged
    return ("sign_flipped" if value == -truth else "digits_changed"), said, word.flagged


def score_page(page: dict, words: list[Word], page_size: list[float]) -> dict:
    cells = page["cells"]
    placed, strays = _place(words, cells, page_size, page["scan"]["skew"])
    outcomes: Counter[str] = Counter({name: 0 for name in OUTCOMES})
    problems = []
    edits = 0
    unflagged_wrong = 0
    needless_flags = 0
    invented = list(strays)
    for cell, group in zip(cells, placed):
        text = " ".join(w.text for w in group)
        edits += edit_distance(cell["text"], text)
        if "amount" not in cell:
            # "31, 2025" out of "December 31, 2025" was printed, so nobody invented it.
            printed = f" {cell['text']} "
            invented += [w for w in group if f" {w.text} " not in printed]
            continue
        outcome, said, flagged = judge_amount(Decimal(cell["amount"]), group)
        outcomes[outcome] += 1
        if outcome in WRONG and not flagged:
            unflagged_wrong += 1
        needless_flags += outcome == "exact" and flagged
        if outcome != "exact":
            problems.append({"page": page["id"], "outcome": outcome, "printed": cell["text"], "read": said, "flagged": flagged})
    edits += sum(len(w.text) for w in strays)
    invented = [w for w in invented if _MONEY_SHAPE.search(w.text) and usable_amount(w.text) is not None]
    for word in invented:
        problems.append({"page": page["id"], "outcome": "invented", "printed": "", "read": word.text, "flagged": word.flagged})
    return {
        "page": page["id"],
        "words": len(words),
        "characters": sum(len(c["text"]) for c in cells),
        "characterEdits": edits,
        "amounts": sum(outcomes.values()),
        **outcomes,
        "invented": len(invented),
        "needlessFlags": needless_flags,
        "unflaggedWrong": unflagged_wrong + sum(not w.flagged for w in invented),
        "problems": problems,
    }


def total(pages: list[dict]) -> dict:
    keys = ("words", "characters", "characterEdits", "amounts", *OUTCOMES, "invented", "needlessFlags", "unflaggedWrong")
    out = {key: sum(p[key] for p in pages) for key in keys}
    out["wrong"] = sum(out[name] for name in WRONG) + out["invented"]
    out["characterAccuracy"] = 1 - out["characterEdits"] / out["characters"] if out["characters"] else 0.0
    out["amountAccuracy"] = out["exact"] / out["amounts"] if out["amounts"] else 0.0
    out["worstPageCharacterAccuracy"] = min((1 - p["characterEdits"] / p["characters"] for p in pages), default=0.0)
    return out


def failures(result: dict, limits: dict) -> list[str]:
    """Compare one run with its limits. An empty list means the run passed."""
    found = []
    if result["amounts"] != limits["amounts"] or result["characters"] != limits["characters"]:
        found.append(
            f"graded {result['amounts']} amounts and {result['characters']} characters, "
            f"but the corpus has {limits['amounts']} and {limits['characters']}"
        )
    for key, label in (("characterAccuracy", "character accuracy"), ("worstPageCharacterAccuracy", "worst page character accuracy"),
                       ("amountAccuracy", "exact amount accuracy")):
        if result[key] < limits[key]:
            found.append(f"{label} {result[key]:.4%} is below {limits[key]:.4%}")
    for key, label in (("wrong", "wrong amounts"), ("unflaggedWrong", "wrong amounts with no review flag"),
                       ("needlessFlags", "correct amounts flagged for review")):
        # Only needless flags may go without a limit; README.md says where and why.
        if key == "needlessFlags" and key not in limits:
            continue
        if result[key] > limits[key]:
            found.append(f"{result[key]} {label}, the limit is {limits[key]}")
    return found
