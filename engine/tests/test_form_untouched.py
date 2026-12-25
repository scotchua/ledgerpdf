"""Forms straight from the program that made them can be listed and filled."""
from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_copy import FormCopyRefusal, form_fields, form_fill_apply, form_fill_preview


def reportlab_form(path: Path, *, height=20, size=12, style="solid", value="") -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    look = {"borderStyle": style} if style else {"borderWidth": 0}
    for row, name in enumerate(("Name", "Amount")):
        canvas.acroForm.textfield(name=name, tooltip=name, x=72, y=700 - 50 * row, width=200, height=height,
                                  fontSize=size, value=value if row == 0 else "", **look)
    canvas.showPage()
    canvas.save()


def plain_blank_form(path: Path, *, da: str, shared_font: bool, body=b"/Tx BMC\nEMC\n") -> None:
    """The empty text part Acrobat and LibreOffice write, with the font beside it or in the form."""
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
                                        Encoding=Name.WinAnsiEncoding))
    fonts = Dictionary(He=font)
    look = pdf.make_stream(body)
    look.Type, look.Subtype, look.BBox = Name.XObject, Name.Form, Array([0, 0, 180, 14])
    look.Resources = Dictionary() if shared_font else Dictionary(Font=fonts)
    field = pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T=String("Name"), F=4, DA=String(da),
        Rect=Array([72, 700, 252, 714]), AP=Dictionary(N=look)))
    pdf.pages[0].Annots = Array([field])
    pdf.Root.AcroForm = Dictionary(Fields=Array([field]), DR=Dictionary(Font=fonts))
    pdf.save(path)


def fill(path: Path, label: str, value: str) -> Path:
    listing = form_fields({"path": str(path), "page_index": 0})
    field = next(row for row in listing["fields"] if row["label"] == label)
    spec = {"path": str(path), "page_index": 0, "source_sha256": listing["source_sha256"],
            "field_id": field["id"], "value": value}
    seen = form_fill_preview(spec)
    output = path.with_name(f"{path.stem}-{label}-filled.pdf")
    form_fill_apply({**spec, "preview_id": seen["preview_id"], "output_path": str(output)})
    after = form_fields({"path": str(output), "page_index": 0})
    assert next(row for row in after["fields"] if row["label"] == label)["value"] == value
    return output


def ink_rows(path: Path, box) -> list[int]:
    """Rows of dark ink inside a page box given in points from the top left, at 4 pixels a point."""
    with pdfium.PdfDocument(path) as pdf:
        pdf.init_forms()
        image = pdf[0].render(scale=4).to_pil().convert("L").crop(tuple(int(v * 4) for v in box))
    return [y for y in range(image.height) if min(image.crop((0, y, image.width, y + 1)).tobytes()) < 90]


@pytest.mark.parametrize("style", ["solid", "inset", "bevelled", "underlined", None])
@pytest.mark.parametrize("height,size", [(14, 9), (16, 12), (18, 12), (20, 12), (20, 0), (36, 0)])
def test_a_blank_field_at_ordinary_sizes_lists_and_fills(tmp_path, style, height, size):
    source = tmp_path / "blank.pdf"
    reportlab_form(source, height=height, size=size, style=style)
    before = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0})
    assert [(row["label"], row["value"]) for row in listing["fields"]] == [("Name", ""), ("Amount", "")]
    fill(source, "Name", "Typed (gjpq)")
    assert source.read_bytes() == before


def test_filled_text_sits_in_the_middle_of_its_box(tmp_path):
    source = tmp_path / "middle.pdf"
    reportlab_form(source, height=20, size=12)
    rows = ink_rows(fill(source, "Name", "Hdg"), (76, 792 - 720 + 2, 200, 792 - 700 - 2))
    assert rows and rows[0] >= 4 and rows[-1] <= 60
    assert abs((rows[0] + rows[-1]) / 2 - 32) <= 6


@pytest.mark.parametrize("da", ["0 0 0 rg /He 10 Tf", "/He 0 Tf 0 g", "/He 10 Tf"])
@pytest.mark.parametrize("shared_font", [False, True])
def test_an_empty_text_part_from_another_program_fills(tmp_path, da, shared_font):
    source = tmp_path / "plain.pdf"
    plain_blank_form(source, da=da, shared_font=shared_font)
    output = fill(source, "Name", "Sample")
    assert ink_rows(output, (72, 78, 252, 92))
    with pikepdf.open(output) as pdf:
        assert Name.He in pdf.pages[0].Annots[0].AP.N.Resources.Font


def test_a_form_made_here_still_fills(tmp_path):
    canvas = Canvas(str(tmp_path / "plain.pdf"), pagesize=(612, 792), invariant=1)
    canvas.drawString(72, 740, "Synthetic")
    canvas.showPage()
    canvas.save()
    source, made = tmp_path / "plain.pdf", tmp_path / "made.pdf"
    fields = [{"name": "Name", "kind": "text", "page_number": 1, "rect": [0.1, 0.2, 0.3, 0.03]}]
    request = {"path": str(source), "fields": fields, "preview_page_number": 1,
               "expected_sha256": sha256(source.read_bytes()).hexdigest()}
    seen = form_author_preview(request)
    form_author_apply({**request, "preview_id": seen["preview_id"], "output_path": str(made)})
    fill(made, "Name", "Typed")


@pytest.mark.parametrize("style", ["solid", "inset", None])
@pytest.mark.parametrize("height", [16, 18, 20])
def test_a_short_field_with_text_does_not_block_the_form(tmp_path, style, height):
    source = tmp_path / "part-filled.pdf"
    reportlab_form(source, height=height, size=12, style=style, value="Old")
    listing = form_fields({"path": str(source), "page_index": 0})
    assert [row["value"] for row in listing["fields"]] == ["Old", ""]
    fill(source, "Amount", "7,500.00")
    fill(source, "Name", "New")


def test_text_that_does_not_fit_is_refused_when_written_not_when_listed(tmp_path):
    source = tmp_path / "blank.pdf"
    reportlab_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = {"path": str(source), "page_index": 0, "source_sha256": listing["source_sha256"],
            "field_id": listing["fields"][0]["id"], "value": "W" * 60}
    with pytest.raises(FormCopyRefusal, match="cannot be shown"):
        form_fill_preview(spec)


@pytest.mark.parametrize("body", [
    b"q\n/Tx BMC\nEMC\nQ\n",                # drawing left open around the text part
    b"0 0 180 14 re\nW\nn\n/Tx BMC\nEMC\n",  # a hidden clip before it
    b"/Tx BMC\nEMC\n1 g\n0 0 180 14 re\nf\n",  # paint that would cover the text
    b"/Foo BMC\nEMC\n",
])
def test_a_blank_field_that_could_hide_text_is_still_refused(tmp_path, body):
    source = tmp_path / "odd.pdf"
    plain_blank_form(source, da="/He 10 Tf 0 g", shared_font=False, body=body)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})


@pytest.mark.parametrize("moved", [b"1 0 0 1 4 24 Tm", b"1 0 0 1 -28 14 Tm", b"1 0 0 1 150 14 Tm"])
def test_saved_text_out_of_view_is_still_refused(tmp_path, moved):
    source = tmp_path / "hidden.pdf"
    reportlab_form(source, height=28, value="1,234,567.00")
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        look = pdf.pages[0].Annots[0].AP.N
        data = look.read_bytes()
        assert b"1 0 0 1 4 14 Tm" in data
        look.write(data.replace(b"1 0 0 1 4 14 Tm", moved))
        pdf.save(source)
    with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE"):
        form_fields({"path": str(source), "page_index": 0})
