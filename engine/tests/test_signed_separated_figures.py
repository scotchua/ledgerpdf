"""Separated accounting signs: provable ordinary cases only, everything else refused."""

import pikepdf
import pytest
from reportlab.lib.colors import black, white
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from workpaper_engine.text import extract_text

FONT = ("Helvetica", 14)
SIGNS = ("(", ")", "-")


def _width(text):
    return stringWidth(text, *FONT)


def _read(path, validated):
    spec = {"path": str(path), "pages": [0]}
    if validated:
        spec["validated_pdf_words"] = True
    return extract_text(spec)["pages"][0]["words"]


def _turn(path, rotation):
    if rotation:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].Rotate = rotation
            pdf.save(path)


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _figures(words):
    return [w for w in words if any(c.isdigit() for c in w["t"])]


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_separated_parentheses_and_trailing_minus_become_one_signed_figure(tmp_path, rotation):
    path = tmp_path / f"accepted-{rotation}.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(612, 792), pageCompression=0)
    sheet.setFont(*FONT)
    rows = iter(range(720, 0, -60))
    sheet.drawString(40, (y := next(rows)), "Spaced parentheses")
    sheet.drawString(260, y, "( 1,234.56 )")
    sheet.drawString(40, (y := next(rows)), "Separate objects")
    sheet.drawString(260, y, "(")
    sheet.drawString(260 + _width("( "), y, "2,345.67")
    sheet.drawString(260 + _width("( 2,345.67 "), y, ")")
    sheet.drawString(40, (y := next(rows)), "Separate trailing minus")
    sheet.drawString(260, y, "3,456.78")
    sheet.drawString(260 + _width("3,456.78") + 6, y, "-")
    sheet.drawString(40, (y := next(rows)), "Spaced trailing minus")
    sheet.drawString(260, y, "4,567.89 -")
    sheet.drawString(40, (y := next(rows)), "Open attached")
    sheet.drawString(260, y, "(5,678.90 )")
    sheet.drawString(40, (y := next(rows)), "Close attached")
    sheet.drawString(260, y, "( 6,789.01)")
    sheet.drawString(40, (y := next(rows)), "Compact forms")
    sheet.drawString(260, y, "(7,890.12)")
    sheet.drawString(400, y, "8,901.23-")
    sheet.drawString(40, (y := next(rows)), "Plain forms")
    sheet.drawString(260, y, "9,012.34")
    sheet.drawString(400, y, "-1,111.11")
    sheet.drawString(40, (y := next(rows)), "Zero")
    sheet.drawString(260, y, "( 0.00 )")
    sheet.save()
    _turn(path, rotation)

    raw = _read(path, False)
    checked = _read(path, True)
    by_text = {w["t"]: w for w in _figures(checked)}
    assert set(by_text) == {"(1,234.56)", "(2,345.67)", "3,456.78-", "4,567.89-", "(5,678.90)",
                            "(6,789.01)", "(7,890.12)", "8,901.23-", "9,012.34", "-1,111.11", "(0.00)"}
    # Claimed sign tokens are part of their figure, not stray words beside it.
    assert [w["t"] for w in checked if w["t"] in SIGNS] == []

    width, height = (612, 792) if rotation == 0 else (792, 612)

    def signs_beside(amount, count):
        """The `count` printed sign tokens nearest an amount (rows are 60 pt apart)."""
        def distance(w):
            return (w["nx"] * width - amount["nx"] * width) ** 2 + (w["ny"] * height - amount["ny"] * height) ** 2
        return sorted((w for w in raw if w["t"] in SIGNS), key=distance)[:count]

    # (figure, the raw amount word, the sign tokens printed around it)
    separated = (("(1,234.56)", "1,234.56", ["(", ")"]), ("(2,345.67)", "2,345.67", ["(", ")"]),
                 ("3,456.78-", "3,456.78", ["-"]), ("4,567.89-", "4,567.89", ["-"]),
                 ("(5,678.90)", "(5,678.90", [")"]), ("(6,789.01)", "6,789.01)", ["("]),
                 ("(0.00)", "0.00", ["(", ")"]))
    for text, amount, expected in separated:
        printed = next(w for w in raw if w["t"] == amount)
        tokens = signs_beside(printed, len(expected))
        assert sorted(token["t"] for token in tokens) == sorted(expected), text
        figure = by_text[text]
        # Exactly the printed sign tokens and the amount: no label, no other cell.
        assert figure["box"] == _union([printed["box"], *(token["box"] for token in tokens)]), text
        assert figure["amount"] == {"t": amount, "box": printed["box"]}, text
        assert figure["rawOccurrenceCount"] == 1
        assert all(0 <= edge <= 1 for edge in figure["box"])
        assert text in figure["row"]
    # Compact and plain figures are exactly what they were.
    for text in ("(7,890.12)", "8,901.23-", "9,012.34", "-1,111.11"):
        word = next(w for w in raw if w["t"] == text)
        assert "amount" not in by_text[text] and by_text[text]["box"] == word["box"]


@pytest.mark.parametrize("rotation", [0, 90])
def test_ambiguous_contradictory_hidden_clipped_graphic_and_disjoint_signs_are_refused(tmp_path, rotation):
    path = tmp_path / f"refused-{rotation}.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(612, 792), pageCompression=0)
    sheet.setFont(*FONT)
    amounts = ("111.11", "222.22", "333.33", "444.44", "555.55", "666.66", "777.77", "888.88",
               "999.99", "1,010.10", "1,111.11", "1,212.12")
    for index, amount in enumerate(amounts):
        sheet.drawString(260, 740 - 40 * index, amount)

    def row(amount):
        return 740 - 40 * amounts.index(amount)

    def after(amount, gap=6):
        return 260 + _width(amount) + gap

    sheet.drawString(260 - _width("- "), row("111.11"), "-")           # leading detached minus
    sheet.drawString(after("222.22"), row("222.22"), "CR")             # credit marker
    sheet.drawString(after("333.33"), row("333.33"), "DR")             # debit marker
    sheet.drawString(260 - _width("( "), row("444.44"), "(")           # unbalanced parenthesis
    sheet.drawString(after("555.55"), row("555.55"), ") -")            # contradictory signs
    sheet._code.append(f"BT /F1 14 Tf 3 Tr {after('666.66'):.3f} {row('666.66')} Td (-) Tj ET")  # hidden
    sheet._code.append(
        f"q 0 0 10 10 re W n BT /F1 14 Tf 0 Tr {after('777.77'):.3f} {row('777.77')} Td (-) Tj ET Q")  # clipped
    sheet.line(after("888.88"), row("888.88") + 5, after("888.88") + 8, row("888.88") + 5)  # graphic-only
    sheet.drawString(after("999.99", 22), row("999.99"), "-")          # disjoint: attributable to nothing
    sheet.drawString(after("1,010.10"), row("1,010.10"), "-")          # a dash before a label, not a sign
    sheet.drawString(after("1,010.10") + _width("- ") + 2, row("1,010.10"), "memo")
    sheet.drawString(after("1,111.11", -3), row("1,111.11"), "-")      # overlaps the last digit
    sheet.drawString(260 - _width("( "), row("1,212.12"), "(")         # parenthesis plus a trailing minus
    sheet.drawString(after("1,212.12"), row("1,212.12"), "-")
    sheet.save()
    _turn(path, rotation)

    assert {w["t"] for w in _read(path, False)} >= set(amounts)  # raw reading still has every word
    checked = [w["t"] for w in _figures(_read(path, True))]
    for amount in amounts:
        assert not any(amount in token for token in checked), (amount, checked)


def test_credit_and_debit_markers_never_take_a_polarity_on_either_layout(tmp_path):
    path = tmp_path / "convention.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(612, 792), pageCompression=0)
    sheet.setFont(*FONT)
    # Debit-normal schedule rows, then credit-normal rows, each with a printed marker.
    for y, label, amount, marker in ((700, "Accounts receivable (debit balance)", "1,000.00", "DR"),
                                     (660, "Accounts payable (credit balance)", "2,000.00", "CR"),
                                     (620, "Deferred revenue", "3,000.00", "CR"),
                                     (580, "Prepaid expense", "4,000.00", "DR")):
        sheet.drawString(40, y, label)
        sheet.drawString(400, y, amount)
        sheet.drawString(400 + _width(amount) + 6, y, marker)
    # A row label alone, or a matching amount elsewhere, is not sign evidence.
    sheet.drawString(40, 540, "Net credit")
    sheet.drawString(400, 540, "5,000.00")
    sheet.drawString(40, 500, "Memo")
    sheet.drawString(400, 500, "1,000.00")
    sheet.save()
    checked = _figures(_read(path, True))
    assert sorted(w["t"] for w in checked) == ["1,000.00", "5,000.00"]
    assert all("amount" not in w for w in checked)
    # The only surviving 1,000.00 is the memo row, which has no marker beside it.
    assert next(w for w in checked if w["t"] == "1,000.00")["row"] == "Memo 1,000.00"


def test_tight_adjacent_columns_are_refused_and_distant_columns_keep_their_own_signs(tmp_path):
    path = tmp_path / "columns.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(612, 792), pageCompression=0)
    sheet.setFont(*FONT)
    minus = _width("-")
    first_end = 40 + _width("1,000.00")
    # Tight: the minus could belong to either figure.
    sheet.drawString(40, 700, "1,000.00")
    sheet.drawString(first_end + 4, 700, "-")
    sheet.drawString(first_end + 4 + minus + 6, 700, "2,000.00")
    # Distant adjacent column: the minus is beside only the first figure.
    sheet.drawString(40, 640, "3,000.00")
    sheet.drawString(first_end + 4, 640, "-")
    sheet.drawString(first_end + 4 + minus + 30, 640, "4,000.00")
    # Far apart: a signed and an unsigned column.
    sheet.drawString(40, 580, "5,000.00")
    sheet.drawString(first_end + 4, 580, "-")
    sheet.drawString(400, 580, "6,000.00")
    # Parentheses of two neighboring columns never swap.
    sheet.drawString(40, 520, "( 7,000.00 )")
    sheet.drawString(40 + _width("( 7,000.00 )") + 30, 520, "( 8,000.00 )")
    sheet.save()
    words = {w["t"]: w for w in _figures(_read(path, True))}
    assert not any(token in words for token in ("1,000.00", "1,000.00-", "2,000.00"))
    assert set(words) >= {"3,000.00-", "4,000.00", "5,000.00-", "6,000.00", "(7,000.00)", "(8,000.00)"}
    assert words["4,000.00"]["box"][0] > words["3,000.00-"]["box"][2]
    assert "amount" not in words["4,000.00"] and "amount" not in words["6,000.00"]
    assert words["(7,000.00)"]["box"][2] < words["(8,000.00)"]["box"][0]


def test_a_painted_over_sign_cannot_authorise_a_negative(tmp_path):
    path = tmp_path / "covered.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(400, 300), pageCompression=0)
    sheet.setFont(*FONT)
    sheet.drawString(40, 240, "123.45")
    x = 40 + _width("123.45") + 6
    sheet.drawString(x, 240, "-")
    sheet.setFillColor(white)
    sheet.rect(x - 1, 236, _width("-") + 2, 16, fill=1, stroke=0)
    sheet.setFillColor(black)
    sheet.drawString(40, 200, "678.90")
    sheet.save()
    assert [w["t"] for w in _figures(_read(path, True))] == ["678.90"]
