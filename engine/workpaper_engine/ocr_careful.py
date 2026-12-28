"""Read a scanned page more than once and trust a figure only when readings agree.

One OCR pass over a financial page misreads figures in ways that look fine: a
dropped leading digit, "5" read as "$", a lost minus sign, a last digit turned
into accented letters. A second pass at another size rarely makes the same
mistake, so agreement is the evidence. A figure without it is read again from a
close crop, and if it still has no agreement it keeps its best reading and is
marked `review`, so nobody mistakes it for a settled number.

Passes can also agree on the same mistake. Two checks do not depend on agreement:
a figure must be punctuated the way money is printed, and it must be the same kind
of number as its neighbors in the column.

Ruled lines are erased from the copy OCR sees first. Boxes and underlines are the
main reason Tesseract skips whole rows on tax forms and statements.

The engines are passed in as plain functions. Nothing here knows which one runs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import re

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# read(image, layout) -> [{"t", "box": [x0, y0, x1, y1] in 0..1 of the image, "conf": 0..100}]
# layout is "page", "block" or "line".
ReadImage = Callable[[Image.Image, str], list[dict]]

# Confidence given to a figure whose readings never agreed. It sits just above the
# floor under which words are dropped: the user should see it, and should check it.
UNSETTLED_CONFIDENCE = 45.0

_FIGURE = re.compile(r"\d")
_AMOUNT = re.compile(r"^[-(]?\$?-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?[-)]?$")
# The same, punctuated the way money is printed, which "4349500" is not.
_PRINTED_MONEY = re.compile(r"^[-(]?\$?-?\d{1,3}(?:(?:,\d{3})+(?:\.\d{2})?|\.\d{2})[-)]?$")
# The two halves of an amount whose comma was lost: "$43" then "495.00".
_BEFORE_LOST_COMMA = re.compile(r"[-(]?\$?\d{1,3}$")
_AFTER_LOST_COMMA = re.compile(r"\d{3}\.\d{2}")
# Symbols that do belong next to a printed figure. Any other character outside
# ASCII means the reading is damaged ("570,06" followed by accented letters).
_KNOWN_SYMBOLS = frozenset("€£¥¢§°–—−‘’“”•®™©")


@dataclass(frozen=True)
class Reading:
    """One full-page pass: the resolution to read at, the layout hint, and a blur in pixels at 300 dpi."""

    dpi: float
    layout: str
    soften: float = 0.0


# Settled on the tuning pages of tools/ocr-accuracy. The first pass supplies the plain words.
VISION_PLAN = (Reading(300, "page"), Reading(240, "page"), Reading(360, "page"))
# Tesseract misses fewer figures when noise and jagged fax edges are softened. The passes differ
# in size and sharpness on purpose: similar passes make the same mistake and then agree on it.
TESSERACT_PLAN = (Reading(240, "block", 1.0), Reading(240, "page", 1.5), Reading(400, "block"), Reading(200, "block"))
TESSERACT_LAYOUTS = {"page": 3, "block": 6, "line": 7}  # its --psm numbers


class ReadFailed(RuntimeError):
    """The engine could not run. The message is safe to show."""


# How many figures on each side of one are compared with it.
_NEIGHBORS = 4

# (padding in text heights, enlargement, blur) of the close-ups tried for an unsettled figure.
_CLOSE_UPS = ((0.3, 1.5, 0.0), (0.6, 1.0, 1.0), (1.0, 0.5, 0.0), (0.6, 2.0, 1.0))
# The same, for a dollar sign that may be a 5. More of them, because most will repeat the mistake.
_DOLLAR_VIEWS = tuple(
    (padding, enlarge, soften)
    for padding, enlarge in ((0.3, 1.5), (0.6, 1.0), (1.0, 0.5), (0.6, 2.0), (0.1, 1.0), (1.0, 0.8))
    for soften in (0.0, 1.0)
)


def _long_runs(mask: np.ndarray, at_least: int) -> np.ndarray:
    """True where a pixel belongs to a horizontal True run of at least this length."""
    height, width = mask.shape
    padded = np.zeros((height, width + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    step = np.diff(padded, axis=1)
    rows, starts = np.nonzero(step == 1)
    _rows, ends = np.nonzero(step == -1)
    keep = ends - starts >= at_least
    marks = np.zeros((height, width + 1), dtype=np.int32)
    np.add.at(marks, (rows[keep], starts[keep]), 1)
    np.add.at(marks, (rows[keep], ends[keep]), -1)
    return np.cumsum(marks, axis=1)[:, :width] > 0


def without_ruled_lines(image: Image.Image, dpi: float) -> Image.Image:
    """Erase long thin lines. Thick strokes stay, so large lettering survives."""
    pixels = np.asarray(image.convert("L")).copy()
    paper = np.percentile(pixels, 90)
    printed = pixels[pixels < paper - 40]
    if not printed.size:
        return image
    ink = np.percentile(printed, 5)  # of the printed pixels, so a nearly empty page works too
    dark = pixels < (ink + paper) / 2
    thick = max(3, round(0.035 * dpi))
    thick_down = _long_runs(dark.T, thick).T
    thick_across = _long_runs(dark, thick)
    lines = (_long_runs(dark, round(0.25 * dpi)) & ~thick_down) | (_long_runs(dark.T, round(0.45 * dpi)).T & ~thick_across)
    for _ in range(max(1, round(dpi / 150))):  # take the soft edge of the line too
        lines[1:] |= lines[:-1].copy()
        lines[:-1] |= lines[1:].copy()
        lines[:, 1:] |= lines[:, :-1].copy()
        lines[:, :-1] |= lines[:, 1:].copy()
    pixels[lines] = int(paper)
    return Image.fromarray(pixels)


def _ink_within(dark: np.ndarray, reach: int) -> np.ndarray:
    """How many dark pixels lie within this many pixels of each pixel, as a square."""
    size = 2 * reach + 1
    sums = np.pad(dark.astype(np.int32), reach + 1).cumsum(0).cumsum(1)
    window = sums[size:, size:] - sums[:-size, size:] - sums[size:, :-size] + sums[:-size, :-size]
    return window[:dark.shape[0], :dark.shape[1]]


def without_specks(image: Image.Image, dpi: float) -> Image.Image:
    """Erase dots with nothing near them. A decimal point always has a digit within the distance checked."""
    pixels = np.asarray(image.convert("L")).copy()
    paper = np.percentile(pixels, 90)
    dark = pixels < paper - 40
    near = _ink_within(dark, max(1, round(0.007 * dpi)))
    alone = dark & (near == _ink_within(dark, round(0.05 * dpi)))
    if not alone.any():
        return image
    pixels[_ink_within(alone, 2) > 0] = int(paper)
    return Image.fromarray(pixels)


def _covered(a: list[float], b: list[float]) -> float:
    """Shared area as a part of the smaller box."""
    wide = min(a[2], b[2]) - max(a[0], b[0])
    high = min(a[3], b[3]) - max(a[1], b[1])
    if wide <= 0 or high <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return wide * high / smaller if smaller > 0 else 0.0


def _rejoined(words: list[dict]) -> list[dict]:
    """Put back together a figure split at its comma ("17," then "370.33-").

    When the comma itself was lost ("$43" then "495.00") the pieces are joined only
    to mark one spot. That reading is not counted: other readings have to show a
    properly punctuated amount there, or the pieces stay apart and marked for review.
    """
    out: list[dict] = []
    for word in sorted(words, key=lambda w: w["box"][0]):
        if re.match(r"\d{3}(?!\d)", word["t"]):
            tall = word["box"][3] - word["box"][1]
            middle = (word["box"][1] + word["box"][3]) / 2
            for before in reversed(out):
                gap = word["box"][0] - before["box"][2]
                if not before["box"][1] < middle < before["box"][3]:
                    continue
                comma_kept = re.search(r"\d,$", before["t"]) and -tall / 2 < gap < tall
                comma_lost = (_BEFORE_LOST_COMMA.match(before["t"]) and _AFTER_LOST_COMMA.match(word["t"])
                              and -tall / 2 < gap < tall)
                if comma_kept or comma_lost:
                    if comma_lost:
                        before["guess"] = [dict(before), dict(word)]
                    before.update(t=before["t"] + word["t"], box=_around([before, word]), conf=min(before["conf"], word["conf"]))
                    break
            else:
                out.append(dict(word))
        else:
            out.append(dict(word))
    return out


def _tidy(text: str) -> str:
    """Repair punctuation that can only have been one thing: 43.045.30 and 414:98."""
    text = re.sub(r"^([-(]?\$?-?)(\d{1,3}(?:[.,]\d{3})+)\.(\d{2}[-)]?)$",
                  lambda m: m[1] + m[2].replace(".", ",") + "." + m[3], text)
    return re.sub(r"^([-(]?\$?-?(?:\d{1,3}(?:,\d{3})+|\d{3}))[:;](\d{2}[-)]?)$", r"\1.\2", text)


def _odd(text: str) -> bool:
    """A figure with a stray mark at either end, or one not punctuated like money: 49.761 (49,761?), 2.0 (20?)."""
    return bool(re.search(r"^[.,:;~=']|[.:;=~]$|^[-(]?\$?\d{1,3}\.(?:\d|\d{3})[-)]?$", text))


def _only_lost_marks(text: str, best: str) -> bool:
    """True when text is best with a comma, point, sign or bracket missing and every digit the same."""
    if re.sub(r"\D", "", text) != re.sub(r"\D", "", best):
        return False
    rest = iter(best)
    return all(ch in rest for ch in text)


def divides_an_amount(words: list[tuple[str, list[float]]], known: list[tuple[str, list[float]]]) -> bool:
    """True when words show, as two pieces without a comma, an amount that known shows whole.

    Both are (text, box) pairs. Two neighboring cells are never one amount in known, so they do not count.
    """
    for text, box in known:
        if "," not in text or not _PRINTED_MONEY.match(text):
            continue
        inside = sorted((w for w in words if _covered(w[1], box) > 0.5), key=lambda w: w[1][0])
        for (left, left_box), (right, right_box) in zip(inside, inside[1:]):
            same_row = left_box[1] < (right_box[1] + right_box[3]) / 2 < left_box[3]
            if same_row and _BEFORE_LOST_COMMA.match(left) and _AFTER_LOST_COMMA.match(right):
                return True
    return False


def _malformed(text: str) -> bool:
    """A figure with a comma or a bracket that no ledger prints: (1,165,66), 1,23.45, 2,919.5315, (1,234.56.

    Only digits, commas, points, a dollar sign and a negative mark are judged, so dates,
    percentages, phone numbers and references with letters, slashes or inner hyphens never are.
    Several points without a comma (1.2.3) are a section or version number.
    """
    body = re.fullmatch(r"([-(]*)\$?-?([\d.,]*\d)([-)]*),?", text.replace("\u2212", "-"))
    if not body or not re.search(r"[.,]", body[2]):
        return False
    if (body[1].count("("), body[1].count("-")) not in ((0, 0), (1, 0), (0, 1)) or body[1].count("(") != body[3].count(")"):
        return True
    return "," in body[2] and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{2})?", body[2])


def _column_kind(text: str) -> str | None:
    """ "whole" for a number without decimals, "cents" for one with two, None for anything else."""
    body = re.fullmatch(r"[-(]?\$?-?[\d,]*\d(\.\d{2})?[-)]?", text)
    return ("cents" if body[1] else "whole") if body else None


def _columns(figures: list[dict], size: tuple[int, int]) -> list[tuple[list[dict], list[dict]]]:
    """For each figure, its nearest neighbors above and below that share its left or right edge."""
    width, height = size
    middle = [(w["box"][1] + w["box"][3]) / 2 * height for w in figures]
    out = []
    for i, word in enumerate(figures):
        tall = (word["box"][3] - word["box"][1]) * height
        best: tuple[list[dict], list[dict]] = ([], [])
        for edge in (2, 0):
            aligned = sorted(
                (abs(middle[j] - middle[i]), j) for j, other in enumerate(figures)
                if abs(middle[j] - middle[i]) > tall / 2 and abs(other["box"][edge] - word["box"][edge]) * width < 0.7 * tall
            )
            above = [figures[j] for _, j in aligned if middle[j] < middle[i]][:_NEIGHBORS]
            below = [figures[j] for _, j in aligned if middle[j] > middle[i]][:_NEIGHBORS]
            if len(above) + len(below) > len(best[0]) + len(best[1]):
                best = (above, below)
        out.append(best)
    return out


def _stands_out(word: dict, above: list[dict], below: list[dict]) -> bool:
    """True when the neighbors are nearly all whole numbers and this has cents, or the reverse."""
    kind = _column_kind(word["t"])
    if kind is None or len(above) + len(below) < 4:
        return False
    if kind == "whole" and not (above and below):
        return False  # a year heads a column of money, and a count may close one
    others = [_column_kind(w["t"]) for w in (*above, *below)]
    unlike = sum(other is not None and other != kind for other in others)
    return unlike >= len(others) - (len(others) >= 6)


def _as_five(text: str) -> str | None:
    """The same figure with its leading dollar sign read as a 5, or None without one."""
    five, changed = re.subn(r"^([-(]?)\$(?=[\d,.])", r"\g<1>5", text)
    return five if changed else None


def _damaged(text: str) -> bool:
    return any(ord(ch) > 126 and ch not in _KNOWN_SYMBOLS for ch in text)


def _groups(readings: list[list[dict]]) -> list[list[list[dict]]]:
    """Collect the figures that sit on the same spot: groups[g][reading] = its words there."""
    groups: list[list[list[dict]]] = []
    for index, words in enumerate(readings):
        for word in words:
            if not _FIGURE.search(word["t"]):
                continue
            home = None
            for group in groups:
                if any(_covered(word["box"], other["box"]) > 0.5 for part in group for other in part):
                    if home is None:
                        home = group
                    else:  # this word bridges two groups, so they are one figure
                        for mine, theirs in zip(home, group):
                            mine.extend(theirs)
                            theirs.clear()
            if home is None:
                home = [[] for _ in readings]
                groups.append(home)
            home[index].append(word)
        groups = [group for group in groups if any(group)]
    for group in groups:
        for part in group:
            part.sort(key=lambda w: w["box"][0])
    return groups


def _around(words: list[dict]) -> list[float]:
    boxes = [w["box"] for w in words]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _close_up(image: Image.Image, box: list[float], padding: float, enlarge: float, soften: float = 0.0) -> Image.Image:
    width, height = image.size
    x0, y0, x1, y1 = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    tall = y1 - y0
    crop = image.crop((
        int(max(0, x0 - padding * tall)), int(max(0, y0 - tall / 4)),
        int(min(width, x1 + padding * tall)), int(min(height, y1 + tall / 4)),
    ))
    if soften:
        crop = crop.filter(ImageFilter.GaussianBlur(soften))
    crop = crop.resize((max(8, int(crop.width * enlarge)), max(8, int(crop.height * enlarge))), Image.Resampling.LANCZOS)
    return ImageOps.expand(crop, 40, fill=int(np.percentile(np.asarray(crop), 90)))


def _settle(group: list[list[dict]], image: Image.Image, read: ReadImage, fives_as_dollars: bool) -> list[dict]:
    """Decide one figure from every reading of it."""
    votes: Counter[str] = Counter()
    for part in group:
        text = _tidy("".join(w["t"] for w in part))
        if text and not _damaged(text) and not any(w.get("guess") for w in part):
            votes[text] += 1
    everything = [w for part in group for w in part]
    box = _around(everything)

    def leader() -> tuple[str | None, int]:
        ranked = votes.most_common(2)
        if not ranked or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
            return None, 0
        return ranked[0]

    # A figure that half the passes did not see at all is as doubtful as one they dispute.
    if len(votes) != 1 or leader()[1] < 2 or leader()[1] * 2 <= len(group) or _odd(next(iter(votes))):
        for view in _CLOSE_UPS:
            text = _tidy("".join(w["t"] for w in sorted(read(_close_up(image, box, *view), "line"), key=lambda w: w["box"][0])))
            if _FIGURE.search(text) and not _damaged(text):
                votes[text] += 1

    barely_a_five = set()
    if fives_as_dollars:  # once a 5 is seen, the dollar signs on that spot were the same 5
        for text in list(votes):
            five = _as_five(text)
            if five and votes[five]:
                if votes[five] < 2:
                    barely_a_five.add(five)
                votes[five] += votes.pop(text)

    best, count = leader()
    if best and _odd(best):  # prefer any reading without the stray mark that was seen twice
        proper = next((text for text, seen in votes.most_common() if seen >= 2 and not _odd(text)), None)
        best, count = (proper, votes[proper]) if proper else (best, 1)
    guessed = next((w["guess"] for w in everything if w.get("guess")), None)
    if guessed and not (best and count >= 2 and _PRINTED_MONEY.match(best)):
        return [_marked(w) for w in guessed]
    if best is None or count < 2:
        money = [text for text, _ in votes.most_common() if _PRINTED_MONEY.match(text)]
        first = next(part for part in group if part)
        if money:
            first = [{**first[0], "t": money[0], "box": box}]
        return [_marked(w) for w in first]
    # Another reading that is also a proper amount is a real disagreement, not noise. The
    # exception is a lone reading that lost a mark which at least three others saw.
    disputed = best in barely_a_five or any(
        text != best and _AMOUNT.match(text) and not (count >= 3 and seen == 1 and _only_lost_marks(text, best))
        for text, seen in votes.items()
    )
    matching = [part for part in group if part and best in ((said := _tidy("".join(w["t"] for w in part))), fives_as_dollars and _as_five(said))]
    # The flattest box is the one that did not reach into a neighboring line.
    whole = min((part for part in matching if len(part) == 1), key=lambda part: part[0]["box"][3] - part[0]["box"][1], default=None)
    if whole or not matching or _AMOUNT.match(best):
        source = whole or everything
        result = [{**source[0], "t": best, "box": whole[0]["box"] if whole else box, "conf": max(w["conf"] for w in source)}]
    else:
        result = matching[0]  # both readings saw separate words here
    if disputed:
        return [_marked(w) for w in result]
    return result


def _marked(word: dict) -> dict:
    return {**word, "conf": min(word["conf"], UNSETTLED_CONFIDENCE), "review": True}


def _check_dollar(word: dict, neighbors: list[dict], image: Image.Image, read: ReadImage) -> dict:
    """Look again at a dollar sign that may be a 5: "$3,168.90" for 53,168.90, or "$,432.10".

    Every full-page pass can make this mistake, so agreement does not clear it. On the tuning
    pages a real dollar sign never came back as a 5 in a close-up, so one such reading is enough
    to prefer the 5 and two settle it. A real dollar sign heads or totals a column that has no
    others, so a close-up that shows it again, with no 5, clears it.
    """
    five = _as_five(word["t"])
    if five is None or _malformed(five):
        return word
    bare = sum("$" not in other["t"] for other in neighbors)
    if not _malformed(word["t"]) and bare * 2 <= len(neighbors):
        return word
    seen = Counter(
        "".join(w["t"] for w in sorted(read(_close_up(image, word["box"], *view), "line"), key=lambda w: w["box"][0]))
        for view in _DOLLAR_VIEWS
    )
    if seen[five]:
        return {**word, "t": five} if seen[five] >= 2 else _marked({**word, "t": five})
    return word if seen[word["t"]] and not _malformed(word["t"]) else _marked(word)


def _check_figures(figures: list[dict], image: Image.Image, read: ReadImage, run: Callable, fives_as_dollars: bool) -> list[dict]:
    """Checks that agreement between readings cannot make: the way a figure is printed and its column."""
    def near() -> list[tuple[list[dict], list[dict]]]:
        return _columns(figures, image.size)

    if fives_as_dollars:
        figures = list(run(lambda pair: _check_dollar(pair[0], [*pair[1][0], *pair[1][1]], image, read), zip(figures, near())))
    return [_marked(word) if _malformed(word["t"]) or _stands_out(word, above, below) else word
            for word, (above, below) in zip(figures, near())]


def read_page(
    image: Image.Image, dpi: float, read: ReadImage, plan: tuple[Reading, ...], *, fives_as_dollars: bool = False
) -> list[dict]:
    """Read one page image. Words carry "review": True when their figure is unsettled.

    fives_as_dollars: the engine reads a 5 as a dollar sign but not a dollar sign as a 5. That
    is true of Tesseract. Apple Vision makes both mistakes, so there a 5 proves nothing.
    """
    clean = without_specks(without_ruled_lines(image, dpi), dpi)

    def one(reading: Reading) -> list[dict]:
        scale = reading.dpi / dpi
        sized = clean.filter(ImageFilter.GaussianBlur(reading.soften * dpi / 300)) if reading.soften else clean
        if abs(scale - 1) >= 0.02:
            size = (max(1, round(clean.width * scale)), max(1, round(clean.height * scale)))
            sized = sized.resize(size, Image.Resampling.LANCZOS)
        return _rejoined(read(sized, reading.layout))

    with ThreadPoolExecutor(len(plan)) as pool:
        readings = list(pool.map(one, plan))
        settled = pool.map(lambda group: _settle(group, clean, read, fives_as_dollars), _groups(readings))
        figures = [{k: v for k, v in w.items() if k != "guess"} for group in settled for w in group]
        figures = _check_figures(figures, clean, read, pool.map, fives_as_dollars)
    words = [w for w in readings[0] if not _FIGURE.search(w["t"])]
    # Plain words the first reading skipped, when two later readings agree on them.
    for index, later in enumerate(readings[1:], start=1):
        for word in later:
            if _FIGURE.search(word["t"]) or any(_covered(word["box"], w["box"]) > 0.2 for w in words):
                continue
            if any(o["t"] == word["t"] and _covered(o["box"], word["box"]) > 0.5 for other in readings[index + 1:] for o in other):
                words.append(word)
    words = [w for w in words if not any(_covered(w["box"], f["box"]) > 0.5 for f in figures)] + figures
    return sorted(words, key=lambda w: (round((w["box"][1] + w["box"][3]) / 2, 2), w["box"][0]))
