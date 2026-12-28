"""Forms filled in Acrobat must open here again, and ours must calculate there.

The box drawings below are what Acrobat 26.003 saved for these same made-up forms. The live run is
tools/delivery_validation/verify_acrobat_forms.py.
"""

from hashlib import sha256
from pathlib import Path
import re
from types import SimpleNamespace
import zlib

import pikepdf
from pikepdf import Array, Name, String
import pypdf
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.binder import export_binder
from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_calc import shown_field_text
from workpaper_engine.form_copy import FormCopyRefusal, form_batch_apply, form_batch_preview, form_fields
from workpaper_engine.production.assembly import assemble_documents
from workpaper_engine.revision.diff_engine import _page_form_values

MONEY = {"kind": "currency", "decimals": 2, "thousands_sep": True, "negative_style": "parens"}
PERCENT = {"kind": "percent", "decimals": 2}


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _author(folder: Path, fields: list[dict]) -> Path:
    src, out = folder / "blank.pdf", folder / "form.pdf"
    canvas = Canvas(str(src), pagesize=(612, 792), invariant=1)
    canvas.drawString(72, 740, "Made-up form")
    canvas.save()
    rows = [{"kind": "text", "page_number": 1, "rect": [0.1, 0.1 + 0.1 * i, 0.28, 0.03], **f}
            for i, f in enumerate(fields)]
    command = {"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": rows}
    form_author_apply({**command, "preview_id": form_author_preview(command)["preview_id"], "output_path": str(out)})
    return out


def _values(path: Path) -> dict:
    return {f["label"]: f["value"] for f in form_fields({"path": str(path), "page_index": 0})["fields"]}


def _fill(src: Path, out: Path, values: dict) -> dict:
    ids = {f["label"]: f["id"] for f in form_fields({"path": str(src), "page_index": 0})["fields"]}
    command = {"path": str(src), "source_sha256": _sha(src),
               "changes": [{"page_index": 0, "field_id": ids[k], "value": v} for k, v in values.items()]}
    form_batch_apply({**command, "preview_id": form_batch_preview(command)["preview_id"], "output_path": str(out)})
    return _values(out)


def _stored(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        return {str(f.T): str(f.get("/V", "")) for f in pdf.Root.AcroForm.Fields}


def _acrobat_saved(path: Path, name: str, value: str, runs: str | None) -> Path:
    """Rewrite one box the way Acrobat saves it: size rounded to two places, its own drawing order."""
    out = path.with_name(f"acrobat-{path.name}")
    with pikepdf.open(path) as pdf:
        field = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == name)
        normal = field.AP.N
        width, height = (float(v) for v in normal.BBox[2:])
        text = "" if runs is None else (
            f"/Tx BMC \nq\n1 1 {width - 2:.4f} {height - 2:.4f} re\nW\nn\nBT\n/Helv 12 Tf\n0 g\n2 7.428 Td\n"
            f"{runs}\nET\nQ\nEMC\n")
        normal.write((f"q\n0.960999 0.968994 1 rg\n0 0 {width:.4f} {height:.4f} re\nf\n0.199997 G\n"
                      f"0.5 0.5 {width - 1:.4f} {height - 1:.4f} re\ns\nQ\n{text}").encode())
        normal.BBox = Array([0, 0, round(width + 0.0001, 4), height])
        normal.Resources[Name("/ProcSet")] = Array([Name("/PDF"), Name("/Text")])
        if runs is None:
            del normal.Resources[Name("/Font")]
        if value:
            field[Name("/V")] = String(value)
        elif Name("/V") in field:
            del field[Name("/V")]
        pdf.save(out)
    return out


def test_amounts_and_percents_are_stored_as_numbers_acrobat_can_read(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"},
                              {"name": "rent", "format": MONEY, "default_value": "-1200"},
                              {"name": "rate", "format": PERCENT, "default_value": "21%"},
                              {"name": "note", "default_value": "$5 fee"},
                              {"name": "odd", "format": {**MONEY, "rounding": "half_even"}, "default_value": "7"}])
    assert _stored(form) == {"wages": "1250.75", "rent": "-1200", "rate": "0.21", "note": "$5 fee", "odd": "$7.00"}
    assert _values(form) == {"wages": "$1,250.75", "rent": "($1,200.00)", "rate": "21.00%",
                             "note": "$5 fee", "odd": "$7.00"}
    filled = tmp_path / "filled.pdf"
    assert _fill(form, filled, {"wages": "51000", "rate": "7.5%"})["wages"] == "$51,000.00"
    assert _stored(filled)["wages"] == "51000" and _stored(filled)["rate"] == "0.075"


def test_forms_saved_with_formatted_amounts_still_open_and_convert_when_edited(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"},
                              {"name": "rate", "format": PERCENT, "default_value": "21%"}])
    old = tmp_path / "old.pdf"
    with pikepdf.open(form) as pdf:
        for field, text in zip(pdf.Root.AcroForm.Fields, ("$1,250.75", "21.00%")):
            field[Name("/V")] = field[Name("/DV")] = String(text)
        pdf.save(old)
    assert _values(old) == {"wages": "$1,250.75", "rate": "21.00%"}
    assert _fill(old, tmp_path / "new.pdf", {"wages": "10", "rate": "5%"}) == {"wages": "$10.00", "rate": "5.00%"}
    assert _stored(tmp_path / "new.pdf") == {"wages": "10", "rate": "0.05"}


def test_an_amount_that_does_not_match_its_box_is_refused(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"}])
    wrong = _acrobat_saved(form, "wages", "9250.75", "($1,250.75) Tj")
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(wrong), "page_index": 0})


def test_amounts_edited_in_acrobat_open_here(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
    saved = _acrobat_saved(form, "wages", "51000.00", "($51,000.00) Tj")
    assert _values(saved) == {"wages": "$51,000.00"}
    assert _fill(saved, tmp_path / "next.pdf", {"wages": "-3"}) == {"wages": "($3.00)"}


def test_a_box_cleared_in_acrobat_opens_and_fills_here(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
    saved = _acrobat_saved(form, "wages", "", None)
    assert _values(saved) == {"wages": ""}
    assert _fill(saved, tmp_path / "next.pdf", {"wages": "42"}) == {"wages": "$42.00"}


def test_words_typed_in_acrobat_open_and_change_here(tmp_path):
    form = _author(tmp_path, [{"name": "note"}])
    saved = _acrobat_saved(form, "note", "Filled in Acrobat",
                           "(Filled ) Tj\n31.98 0 Td\n(in ) Tj\n12.66 0 Td\n(Acrobat) Tj")
    assert _values(saved) == {"note": "Filled in Acrobat"}
    assert _fill(saved, tmp_path / "next.pdf", {"note": "Changed here"}) == {"note": "Changed here"}
    with pikepdf.open(tmp_path / "next.pdf") as pdf:
        drawn = pdf.Root.AcroForm.Fields[0].AP.N.read_bytes()
    assert drawn.count(b"Tj") == 1 and b"Acrobat" not in drawn


@pytest.mark.parametrize("runs", [
    "(Filled ) Tj\n90 0 Td\n(in Acrobat) Tj",      # a gap a reader would see
    "(Filled ) Tj\n0 0 Td\n(in Acrobat) Tj",       # words on top of each other
    "(Filled ) Tj\n31.98 -9 Td\n(in Acrobat) Tj",  # a second line
    "(Filled ) Tj\n31.98 0 Td\n() Tj\n0 0 Td\n(in Acrobat) Tj",  # an empty run
])
def test_words_that_are_not_one_plain_line_are_still_refused(tmp_path, runs):
    saved = _acrobat_saved(_author(tmp_path, [{"name": "note"}]), "note", "Filled in Acrobat", runs)
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(saved), "page_index": 0})


@pytest.mark.parametrize("step", ["0.24", "-0.24"])
def test_small_steps_cannot_add_up_to_a_hidden_or_covered_digit(tmp_path, step):
    form = _author(tmp_path, [{"name": "wages", "format": {**MONEY, "decimals": 0}, "default_value": "1"}])
    width = {"$": 6.672, "1": 6.672, ",": 3.336, "2": 6.672, "5": 6.672}
    runs = "($) Tj\n" + "\n".join(f"{width[a] + 5 * float(step):.3f} 0 Td\n({b}) Tj" for a, b in zip("$1,25", "1,250"))
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(_acrobat_saved(form, "wages", "1250", runs)), "page_index": 0})
    runs = "($1,2) Tj\n23.352 0 Td\n" + f"() Tj\n{step} 0 Td\n" * 300 + "(50) Tj"
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(_acrobat_saved(form, "wages", "1250", runs)), "page_index": 0})


def test_a_tiny_negative_shown_by_acrobat_opens_and_changes_here(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
    saved = _acrobat_saved(form, "wages", "-0.004", "(\\050$0.00\\051) Tj")
    assert _values(saved) == {"wages": "$0.00"}
    assert _fill(saved, tmp_path / "next.pdf", {"wages": "5"}) == {"wages": "$5.00"}
    wrong = _acrobat_saved(form, "wages", "-3", "(\\050$0.00\\051) Tj")
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(wrong), "page_index": 0})


def test_a_box_with_drawn_lines_is_not_taken_for_a_cleared_one(tmp_path):
    saved = _acrobat_saved(_author(tmp_path, [{"name": "note"}]), "note", "", None)
    with pikepdf.open(saved, allow_overwriting_input=True) as pdf:
        normal = pdf.Root.AcroForm.Fields[0].AP.N
        normal.write(normal.read_bytes() + b"q\n4 18 m\n10 18 l\n6 4 l\nS\nQ\n")
        pdf.save(saved)
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(saved), "page_index": 0})


def test_legacy_copies_without_the_calculation_record_still_open_and_fill(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "-1250.75"},
                              {"name": "rate", "format": PERCENT, "default_value": "21%"}])
    shown = {"wages": "($1,250.75)", "rate": "21.00%"}
    legacy = tmp_path / "legacy.pdf"
    with pikepdf.open(form) as pdf:
        # Older exports omitted the record. Keep testing that file format explicitly.
        del pdf.Root.AcroForm["/LedgerCalc"]
        pdf.save(legacy)
    flat, package = tmp_path / "flat.pdf", tmp_path / "package.pdf"
    export_binder({"sources": {"a": str(legacy)}, "pages": [{"id": "p0", "source": "a", "index": 0}],
                   "annotations": [], "flatten": True, "output": str(flat)})
    assemble_documents([{"sourcePath": str(legacy)}], str(package), include_toc=False)
    for copy in (flat, package):
        with pikepdf.open(copy) as pdf:
            assert "/LedgerCalc" not in pdf.Root.AcroForm
        assert _values(copy) == shown
    assert _fill(package, tmp_path / "next.pdf", {"wages": "10", "rate": "5%"}) == {"wages": "$10.00", "rate": "5.00%"}
    assert _stored(tmp_path / "next.pdf") == {"wages": "10", "rate": "0.05"}


def test_other_readers_report_what_the_box_shows(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"},
                              {"name": "rate", "format": PERCENT, "default_value": "21%"}])
    shown = {"wages": "$1,250.75", "rate": "21.00%"}
    old = tmp_path / "old.pdf"
    with pikepdf.open(form) as pdf:
        assert _page_form_values(pdf.pages[0].obj) == shown
        for field in pdf.Root.AcroForm.Fields:
            field[Name("/V")] = String(shown[str(field.T)])
        assert _page_form_values(pdf.pages[0].obj) == shown  # so old and new copies compare as equal
        pdf.save(old)
    for path in (form, old):
        annots = [a.get_object() for a in pypdf.PdfReader(str(path)).pages[0]["/Annots"]]
        assert {a["/T"]: shown_field_text(a, a["/V"]) for a in annots} == shown


@pytest.mark.parametrize("name,value", [("rate", "21"), ("rate", "7.5"), ("wages", "1250.756")])
def test_other_readers_leave_a_value_another_program_printed_as_saved(tmp_path, name, value):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"},
                              {"name": "rate", "format": PERCENT, "default_value": "1%"}])
    saved = _acrobat_saved(form, name, value, f"({value}) Tj")
    with pikepdf.open(saved) as pdf:
        assert _page_form_values(pdf.pages[0].obj)[name] == value
    annots = [a.get_object() for a in pypdf.PdfReader(str(saved)).pages[0]["/Annots"]]
    assert {a["/T"]: shown_field_text(a, a["/V"]) for a in annots}[name] == value


@pytest.mark.parametrize("moved", [0, 0.05, 1.19, -1.19])
def test_a_figure_printed_in_separate_pieces_is_refused(tmp_path, moved):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
    with pikepdf.open(form) as pdf:
        drawn = pdf.Root.AcroForm.Fields[0].AP.N.read_bytes()
    size = float(re.search(rb" ([\d.]+) Tf", drawn)[1])
    first, dot = (pdfmetrics.stringWidth(part, "Helvetica", size) for part in ("$1,250", "."))
    runs = f"($1,250) Tj\n{first + moved:.4f} 0 Td\n(.) Tj\n{dot - 2 * moved:.4f} 0 Td\n(25) Tj"
    saved = _acrobat_saved(form, "wages", "1250.25", runs)
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(saved), "page_index": 0})


def test_a_long_sentence_typed_in_acrobat_opens(tmp_path):
    text = "We agreed all of the wages in box 1 to the final W-2 forms, less two small items."
    form = _author(tmp_path, [{"name": "note", "rect": [0.03, 0.1, 0.94, 0.03]}])
    words = [f"{word} " for word in text.split(" ")]
    words[-1] = words[-1][:-1]
    runs = f"({words[0]}) Tj"
    for before, word in zip(words, words[1:]):  # Acrobat's own rounding, about 0.002 of the size a word
        runs += f"\n{pdfmetrics.stringWidth(before, 'Helvetica', 12) - 0.024:.3f} 0 Td\n({word}) Tj"
    assert _values(_acrobat_saved(form, "note", text, runs)) == {"note": text}


@pytest.mark.parametrize("broken", [Array([1]), Name("/Off"), String("x"), None])
def test_a_damaged_box_drawing_does_not_stop_the_other_readers(tmp_path, broken):
    form = _author(tmp_path, [{"name": "rate", "format": PERCENT, "default_value": "21%"}])
    damaged = tmp_path / "damaged.pdf"
    with pikepdf.open(form) as pdf:
        field = pdf.Root.AcroForm.Fields[0]
        if broken is None:
            del field[Name("/AP")]
        else:
            field.AP[Name("/N")] = broken
        assert _page_form_values(pdf.pages[0].obj) == {"rate": "0.21"}
        pdf.save(damaged)
    (box,) = (a.get_object() for a in pypdf.PdfReader(str(damaged)).pages[0]["/Annots"])
    assert shown_field_text(box, box["/V"]) == "0.21"


def test_a_copy_refuses_to_carry_through_clipped_digits(tmp_path):
    form = _author(tmp_path, [{"name": "wages", "default_value": "125.00"}, {"name": "note"}])
    with pikepdf.open(form, allow_overwriting_input=True) as pdf:
        normal = pdf.Root.AcroForm.Fields[0].AP.N
        data = re.sub(rb"(?m)/([A-Za-z0-9]+) [\d.]+ Tf", rb"/\1 12 Tf", normal.read_bytes())
        data, placed = re.subn(rb"1 0 0 1 [\d.]+ [\d.]+ Tm", b"1 0 0 1 4 14 Tm", data)
        data, clipped = re.subn(rb"1 1 ([\d.]+) [\d.]+ re\s+W\s+n", rb"1 1 \1 18 re W n", data)
        assert (placed, clipped) == (1, 1)
        normal.write(data)
        pdf.save(form)
    out = tmp_path / "next.pdf"
    with pytest.raises(FormCopyRefusal, match="complete text"):
        _fill(form, out, {"note": "Changed here"})
    assert not out.exists()


@pytest.mark.parametrize("acrobat", [True, False])
def test_an_amount_with_ink_matching_its_background_is_refused(tmp_path, acrobat):
    if acrobat:
        form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
        saved = _acrobat_saved(form, "wages", "1250.75", "($1,250.75) Tj")
        background, before, after = b"0.960999 0.968994 1 rg", b"\n0 g\n", b"\n1 g\n"
    else:
        saved = _author(tmp_path, [{"name": "wages", "default_value": "125.00"}])
        background, before, after = b"0.961 0.969 1 rg", b"\n0 0 0 rg\n", b"\n1 1 1 rg\n"
    with pikepdf.open(saved, allow_overwriting_input=True) as pdf:
        normal = pdf.Root.AcroForm.Fields[0].AP.N
        data = normal.read_bytes()
        assert background in data and before in data
        normal.write(data.replace(background, b"1 1 1 rg").replace(before, after))
        pdf.save(saved)
    with pytest.raises(FormCopyRefusal):
        _values(saved)


@pytest.mark.parametrize("library", ["pikepdf", "pypdf"])
def test_reporting_caps_decoded_bytes_per_field(tmp_path, monkeypatch, library):
    from workpaper_engine import form_calc

    limits = []

    class TrackingDecoder:
        def __init__(self):
            self.decoder = zlib.decompressobj()

        def decompress(self, data, max_length=0):
            limits.append(max_length)
            return self.decoder.decompress(data, max_length)

        def __getattr__(self, name):
            return getattr(self.decoder, name)

    monkeypatch.setattr(form_calc, "zlib", SimpleNamespace(decompressobj=TrackingDecoder, error=zlib.error),
                        raising=False)
    monkeypatch.setattr(form_calc, "MAX_REPORT_AP_BYTES", 512, raising=False)
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"}])
    with pikepdf.open(form, allow_overwriting_input=True) as pdf:
        normal = pdf.Root.AcroForm.Fields[0].AP.N
        normal.write(normal.read_bytes() + b"\n% " + b"test " * 150 + b"\n")
        pdf.save(form)
    with pikepdf.open(form) as pdf:
        assert str(pdf.Root.AcroForm.Fields[0].AP.N.Filter) == "/FlateDecode"
        if library == "pikepdf":
            assert _page_form_values(pdf.pages[0].obj) == {"wages": "1250.75"}
    if library == "pypdf":
        from workpaper_engine.document_intelligence.analyzer import analyze_pdf

        assert analyze_pdf(str(form)).pages[0].form_fields[0].value == "1250.75"
    assert limits == [512]


def test_reporting_caps_decoded_appearance_bytes_for_the_file(tmp_path, monkeypatch):
    from workpaper_engine import form_calc
    from workpaper_engine.production.preview import _collect_form_info

    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1250.75"},
                              {"name": "rent", "format": MONEY, "default_value": "1450.25"}])
    with pikepdf.open(form) as pdf:
        first, second = [len(f.AP.N.read_bytes()) for f in pdf.Root.AcroForm.Fields]
        monkeypatch.setattr(form_calc, "MAX_REPORT_AP_TOTAL_BYTES", first + second - 1, raising=False)
        assert _collect_form_info(pdf)[2] == {"wages": "$1,250.75", "rent": "1450.25"}


@pytest.mark.parametrize("reader", ["revision", "document intelligence"])
def test_readers_report_changes_to_values_on_linked_field_parents(tmp_path, reader):
    from workpaper_engine.document_intelligence.analyzer import analyze_pdf
    from workpaper_engine.revision.diff_engine import compare_aligned_pair

    source, before, after = (tmp_path / name for name in ("source.pdf", "before.pdf", "after.pdf"))
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        pdf.add_blank_page()
        pdf.save(source)
    rect = [0.1, 0.1, 0.28, 0.03]
    command = {"path": str(source), "expected_sha256": _sha(source), "preview_page_number": 1,
               "fields": [{"kind": "text", "name": "rate", "page_number": 1, "rect": rect,
                           "widgets": [{"page_number": n, "rect": rect} for n in (1, 2)],
                           "default_value": "21%", "format": PERCENT}]}
    form_author_apply({**command, "preview_id": form_author_preview(command)["preview_id"], "output_path": str(before)})
    assert _fill(before, after, {"rate": "25%"}) == {"rate": "25.00%"}
    with pikepdf.open(after) as pdf:
        assert str(pdf.Root.AcroForm.Fields[0].V) == "0.25"
        assert all("/V" not in page.Annots[0] for page in pdf.pages)
    if reader == "revision":
        assert compare_aligned_pair(before, after, 1, 1)["formsChanged"]
        with pikepdf.open(after) as pdf:
            assert _page_form_values(pdf.pages[1].obj) == {"rate": "25.00%"}
    else:
        for path, value in [(before, "21.00%"), (after, "25.00%")]:
            assert [p.form_fields[0].value for p in analyze_pdf(str(path)).pages] == [value, value]


@pytest.mark.parametrize("runs,expected", [
    (r"(\050$0.00\051) Tj", "($0.00)"),
    (r"(\($0.00\)) Tj", "($0.00)"),
    ("($0.00) Tj", "$0.00"),
])
def test_reporting_uses_the_accounting_zero_printed_in_the_box(tmp_path, runs, expected):
    form = _author(tmp_path, [{"name": "wages", "format": MONEY, "default_value": "1"}])
    saved = _acrobat_saved(form, "wages", "-0.004", runs)
    with pikepdf.open(saved) as pdf:
        assert _page_form_values(pdf.pages[0].obj) == {"wages": expected}
    (box,) = pypdf.PdfReader(str(saved)).pages[0]["/Annots"]
    box = box.get_object()
    assert shown_field_text(box, box["/V"]) == expected


@pytest.mark.parametrize("fmt,script,raw,shown", [
    (MONEY, 'AFNumber_Format(2,0,2,0,"$",true);', "1250.75", "$1,250.75"),
    (PERCENT, "  AFPercent_Format(2,\t0);  ", "0.21", "21.00%"),
])
def test_allowlisted_format_action_spacing_does_not_prevent_filling(tmp_path, fmt, script, raw, shown):
    form = _author(tmp_path, [{"name": "amount", "format": fmt, "default_value": "1"}])
    saved = _acrobat_saved(form, "amount", raw, f"({shown}) Tj")
    with pikepdf.open(saved, allow_overwriting_input=True) as pdf:
        del pdf.Root.AcroForm["/LedgerCalc"]
        pdf.Root.AcroForm.Fields[0].AA.F.JS = String(script)
        pdf.save(saved)
    assert _values(saved) == {"amount": shown}
