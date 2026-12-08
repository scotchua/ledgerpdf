"""Native Edit a copy: selection, visible geometry, provenance and refusals."""
from __future__ import annotations

import base64
import ctypes
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
import zlib

import pikepdf
import pypdfium2 as pdfium
from pypdfium2 import raw
import pytest
from pikepdf import Array, Dictionary, Name, String
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
import reportlab
from PIL import Image, ImageChops

from workpaper_engine import session_store
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.edit_copy_restore import restore_edit_copy


def _source(path: Path, *, vera: bool = False) -> None:
    if vera:
        pdfmetrics.registerFont(TTFont("LedgerEditTestVera", str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    if vera:
        canvas.setFont("LedgerEditTestVera", 15)
    for y, label in ((300, "January invoice"), (250, "February receipt")):
        canvas.drawString(64, y, label)
        canvas.drawString(360, y, "8,175.00")
    canvas.showPage()
    canvas.drawString(45, 260, "Untouched control page")
    canvas.save()


def _amount_target(listing: dict, row: str) -> dict:
    return next(item for item in listing["targets"] if item["text"] == "8,175.00" and row in item["row"])


def _words(path: Path, index: int) -> str:
    with pdfium.PdfDocument(path) as doc:
        return doc[index].get_textpage().get_text_bounded()


def _pixels(path: Path, index: int) -> bytes:
    with pdfium.PdfDocument(path) as doc:
        return doc[index].render(scale=2).to_pil().convert("RGB").tobytes()


def test_remove_exact_duplicate_in_separate_copy_and_reject_implicit_delete(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "removed.pdf"
    _source(source)
    original = source.read_bytes()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    target = _amount_target(listing, "February")
    request = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
               "targetId": target["id"]}
    for invalid in ({}, {"replacement": ""}, {"operation": "remove", "replacement": "9"},
                    {"operation": "remove", "replacement": ""}, {"operation": "discard"}):
        with pytest.raises(ValueError):
            edit_copy_preview({**request, **invalid})
    preview = edit_copy_preview({**request, "operation": "remove"})
    assert preview["before"] == "8,175.00" and preview["after"] == ""
    assert preview["beforeImage"] != preview["afterImage"]
    replace = edit_copy_preview({**request, "replacement": "85"})
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**request, "operation": "remove", "previewId": replace["previewId"],
                         "output": str(output)})
    assert not output.exists()
    edit_copy_apply({**request, "operation": "remove", "previewId": preview["previewId"],
                     "output": str(output), "actor": "agent"})
    assert source.read_bytes() == original and _pixels(source, 1) == _pixels(output, 1)
    after = edit_copy_targets({"path": str(output), "pageIndex": 0})
    assert _amount_target(after, "January")["rect"] == _amount_target(listing, "January")["rect"]
    assert [t["text"] for t in after["targets"]].count("8,175.00") == 1
    assert after["provenance"]["before"] == "8,175.00" and after["provenance"]["after"] == ""
    assert after["provenance"]["actor"] == "agent"
    if shutil.which("pdftotext"):
        text = subprocess.check_output(["pdftotext", str(output), "-"]).decode()
        assert text.count("8,175.00") == 1 and "February receipt" in text


def test_remove_only_text_from_page(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "output.pdf"
    canvas = Canvas(str(source), invariant=1)
    canvas.drawString(180, 630, "Remove this one line")
    canvas.save()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    request = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
               "targetId": listing["targets"][0]["id"], "operation": "remove"}
    preview = edit_copy_preview(request)
    edit_copy_apply({**request, "previewId": preview["previewId"], "output": str(output)})
    assert not _words(output, 0).strip()


def test_remove_last_text_preserves_artwork_beneath_it(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "output.pdf"
    canvas = Canvas(str(source), pagesize=(400, 400), invariant=1)
    canvas.setFillColorRGB(0, 0.5, 0.75)
    canvas.rect(60, 155, 195, 45, stroke=0, fill=1)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.drawString(75, 175, "Word printed on the logo")
    canvas.save()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    cmd = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
           "targetId": listing["targets"][0]["id"], "operation": "remove"}
    preview = edit_copy_preview(cmd)
    edit_copy_apply({**cmd, "previewId": preview["previewId"], "output": str(output)})
    with pdfium.PdfDocument(output) as pdf:
        page = pdf[0]
        assert len(list(page.get_objects())) == 1 and not _words(output, 0).strip()
        image = page.render(scale=1).to_pil().convert("RGB")
        assert len(image.crop((75, 215, 190, 232)).getcolors()) == 1
        assert image.getpixel((90, 222))[2] > 170 and image.getpixel((90, 222))[0] < 20


def test_duplicate_rows_rotated_page_preview_apply_restore_and_exclusive_output(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "edited.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.pages[0].obj[Name("/CropBox")] = Array([20, 20, 480, 380])
        rotated = BytesIO()
        pdf.save(rotated)
    source.write_bytes(rotated.getvalue())
    original = source.read_bytes()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0, "includePageImage": True})
    assert listing["sha256"] == sha256(original).hexdigest()
    assert listing["pageCount"] == 2
    assert listing["targetCount"] == 4
    assert listing["capped"] is False and "nextOffset" not in listing
    assert base64.b64decode(listing["pageImage"]).startswith(b"\x89PNG")
    january = _amount_target(listing, "January")
    february = _amount_target(listing, "February")
    assert january["id"] != february["id"] and january["rect"] != february["rect"]
    assert all(0 <= v <= 1 for v in february["rect"])
    spec = {"path": str(source), "pageIndex": 0, "targetId": february["id"],
            "expectedSha256": listing["sha256"], "replacement": "8,275.00"}
    preview = edit_copy_preview(spec)
    assert preview["before"] == "8,175.00" and preview["after"] == "8,275.00"
    assert preview["affectedLinks"] == 0
    assert base64.b64decode(preview["beforeImage"]).startswith(b"\x89PNG")
    assert base64.b64decode(preview["afterImage"]).startswith(b"\x89PNG")
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"],
                               "output": str(output), "actor": "user", "who": "QA"})
    assert output.exists() and source.read_bytes() == original
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert applied["parentSha256"] == listing["sha256"]
    text = _words(output, 0)
    assert text.count("8,175.00") == 1 and text.count("8,275.00") == 1
    assert "January invoice" in text and "February receipt" in text
    assert _pixels(source, 1) == _pixels(output, 1)
    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record and record["before"] == "8,175.00" and record["after"] == "8,275.00"
        assert record["parentSha256"] == listing["sha256"] and record["who"] == "QA"
    derived = edit_copy_targets({"path": str(output), "pageIndex": 0})
    assert derived["parentSha256"] == listing["sha256"]
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert output.read_bytes() and source.read_bytes() == original
    if shutil.which("pdftotext"):
        extracted = subprocess.check_output(["pdftotext", str(output), "-"]).decode()
        assert extracted.count("8,175.00") == 1 and extracted.count("8,275.00") == 1
    if shutil.which("pdftoppm"):
        for page_no in (1, 2):
            for selected, stem in ((source, "source"), (output, "edited")):
                subprocess.run(["pdftoppm", "-f", str(page_no), "-l", str(page_no),
                                "-r", "144", "-png", "-singlefile", str(selected),
                                str(tmp_path / f"{stem}-{page_no}")], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with Image.open(tmp_path / "source-1.png") as before_image, \
                Image.open(tmp_path / "edited-1.png") as after_image:
            changed = ImageChops.difference(before_image.convert("RGB"), after_image.convert("RGB")).getbbox()
            assert changed is not None
            width, height = before_image.size
            l, t, r, b = february["rect"]
            assert changed[0] >= l * width - 12 and changed[1] >= t * height - 12
            assert changed[2] <= r * width + 20 and changed[3] <= b * height + 12
        with Image.open(tmp_path / "source-2.png") as before_image, \
                Image.open(tmp_path / "edited-2.png") as after_image:
            assert before_image.convert("RGB").tobytes() == after_image.convert("RGB").tobytes()


@pytest.mark.parametrize("change", [{"replacement": "8,275.00"}, {"operation": "remove"}])
def test_editable_binder_keeps_record_and_only_removes_its_stale_evidence_link(tmp_path, change):
    original = tmp_path / "unbound.pdf"
    binder = tmp_path / "binder.pdf"
    output = tmp_path / "edited-binder.pdf"
    _source(original)
    with pikepdf.open(original) as pdf:
        page = pdf.pages[0].obj
        dest = Array([page, Name("/Fit")])
        annots = []
        for name, left in (("ordinary-document-link", 10), ("wpt-tape-link-0000-0000", 25)):
            annots.append(pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Link"),
                Rect=Array([left, 10, left + 10, 20]), NM=String(name), Dest=dest)))
        pdf.pages[1].obj[Name("/Annots")] = Array(annots)
        session = {"formatVersion": 8,
                   "pages": [{"id": "pg1", "source": "src", "index": 0, "rotate": 0},
                             {"id": "pg2", "source": "src", "index": 1, "rotate": 0}],
                   "sources": [], "marks": [],
                   "tapes": [{"id": "tp1", "entries": [
                       {"source": {"page": "pg1", "rect": [.7, .3, .8, .4]}},
                       {"source": {"page": "pg1", "rect": [.7, .35, .8, .45]}}]}],
                   "footingExceptions": [{"id": "ex1", "detail": "Open item", "page": "pg1"}]}
        session_store.embed_session(pdf, session)
        pdf.save(binder)
    listing = edit_copy_targets({"path": str(binder), "pageIndex": 0})
    target = _amount_target(listing, "February")
    spec = {"path": str(binder), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["sha256"], **change}
    preview = edit_copy_preview(spec)
    assert preview["affectedLinks"] == 2  # One logical link had no external PDF annotation.
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pikepdf.open(output) as pdf:
        names = [str(a.get(Name("/NM"))) for a in pdf.pages[1].obj[Name("/Annots")]]
        assert names == ["ordinary-document-link"]
        recovered = session_store.read_session(pdf)
        assert recovered["payload_intact"] is True and recovered["geometry_matches"] is True
        assert recovered["changed_evidence_page_ids"] == ["pg1"]
        assert recovered["session"]["footingExceptions"][0]["id"] == "ex1"
    derived = edit_copy_targets({"path": str(output), "pageIndex": 0})
    assert derived["parentSha256"] == listing["sha256"]
    with pytest.raises(ValueError, match="changed review evidence"):
        edit_copy_preview({"path": str(output), "pageIndex": 0,
                           "targetId": derived["targets"][0]["id"],
                           "expectedSha256": derived["sha256"], "replacement": "Revised"})


def test_vera_euro_and_unsupported_font_or_document_structure(tmp_path):
    source = tmp_path / "vera.pdf"
    _source(source, vera=True)
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    target = _amount_target(listing, "February")
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["sha256"], "replacement": "€8,275.00"}
    preview = edit_copy_preview(spec)
    assert preview["after"] == "€8,275.00"
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "€8,375.00", "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    other = _amount_target(listing, "January")
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "targetId": other["id"], "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong-target.pdf")})
    with pytest.raises(ValueError, match="target changed"):
        edit_copy_apply({**spec, "pageIndex": 1, "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong-page.pdf")})
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview({**spec, "expectedSha256": "0" * 64})
    with pytest.raises(ValueError, match="target changed"):
        edit_copy_preview({**spec, "targetId": "0" * 32})
    assert not (tmp_path / "wrong.pdf").exists()
    assert not (tmp_path / "wrong-target.pdf").exists()
    assert not (tmp_path / "wrong-page.pdf").exists()

    bold = tmp_path / "bold.pdf"
    pdfmetrics.registerFont(TTFont("LedgerEditTestVeraBold", str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf")))
    canvas = Canvas(str(bold), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerEditTestVeraBold", 15)
    canvas.drawString(100, 200, "Unsupported bold text")
    canvas.save()
    assert edit_copy_targets({"path": str(bold), "pageIndex": 0})["targets"] == []

    tagged = tmp_path / "tagged.pdf"
    with pikepdf.open(source) as pdf:
        pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
        pdf.save(tagged)
    with pytest.raises(ValueError, match="tagged"):
        edit_copy_targets({"path": str(tagged), "pageIndex": 0})
    signed = tmp_path / "signed-marker.pdf"
    with pikepdf.open(source) as pdf:
        pdf.Root[Name("/Perms")] = pdf.make_indirect(Dictionary(DocMDP=Dictionary()))
        pdf.save(signed)
    with pytest.raises(ValueError, match="Signed"):
        edit_copy_targets({"path": str(signed), "pageIndex": 0})
    encrypted = tmp_path / "encrypted.pdf"
    with pikepdf.open(source) as pdf:
        pdf.save(encrypted, encryption=pikepdf.Encryption(owner="owner", user=""))
    with pytest.raises(ValueError, match="Encrypted"):
        edit_copy_targets({"path": str(encrypted), "pageIndex": 0})


def test_target_windows_and_publication_recheck(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _source(source)
    first = edit_copy_targets({"path": str(source), "pageIndex": 0, "targetLimit": 2})
    assert first["capped"] and first["targetCount"] == 4 and first["nextOffset"] == 2
    later = edit_copy_targets({"path": str(source), "pageIndex": 0,
                               "targetLimit": 2, "targetOffset": 2})
    assert not later["capped"] and "nextOffset" not in later
    assert {t["id"] for t in first["targets"]}.isdisjoint(t["id"] for t in later["targets"])
    with pytest.raises(ValueError, match="window"):
        edit_copy_targets({"path": str(source), "pageIndex": 0, "targetLimit": 501})
    target = _amount_target(later, "February")
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": first["sha256"], "replacement": "8,275.00"}
    preview = edit_copy_preview(spec)
    from workpaper_engine import edit_copy

    def changed(*_):
        raise ValueError("The source changed while applying. Preview again.")

    monkeypatch.setattr(edit_copy, "require_current_snapshot", changed)
    destination = tmp_path / "not-published.pdf"
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(destination)})
    assert not destination.exists()


def test_inherited_resources_survive_and_final_text_is_at_selected_position(tmp_path):
    source = tmp_path / "inherited-vera.pdf"
    derived = tmp_path / "derived.pdf"
    _source(source, vera=True)
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0].obj
        resources = page[Name("/Resources")]
        page[Name("/Parent")][Name("/Resources")] = resources
        del page[Name("/Resources")]
        pdf.save(derived)
    listing = edit_copy_targets({"path": str(derived), "pageIndex": 0})
    target = _amount_target(listing, "February")
    spec = {"path": str(derived), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["sha256"], "replacement": "€8,275.00"}
    preview = edit_copy_preview(spec)
    output = tmp_path / "edited-inherited.pdf"
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    edited = edit_copy_targets({"path": str(output), "pageIndex": 0})
    replacement = next(item for item in edited["targets"] if item["text"] == "€8,275.00")
    assert abs(replacement["rect"][0] - target["rect"][0]) < .02
    assert abs(replacement["rect"][1] - target["rect"][1]) < .02
    with pikepdf.open(output) as pdf:
        assert Name("/Resources") in pdf.pages[0].obj
        assert Name("/Font") in pdf.pages[0].obj[Name("/Resources")]
    assert _words(output, 0).count("€8,275.00") == 1


@pytest.mark.parametrize(("prefix", "error"), [
    (b"BT 7 Tr ET BT 0 Tr ET", "clipping"),
    (b"/Span << /ActualText (retained original) >> BDC EMC", "marked or layered"),
    (b"BT 1.5 Tc ET", "spacing"),
    (b"0 0.5 0.7 0 k", "color space"),
    (b'BT /F1 9 Tf 1 0 () " ET', "spacing"),
])
def test_refuses_page_features_lost_by_replacing_an_object(tmp_path, prefix, error):
    base, source = tmp_path / "plain.pdf", tmp_path / "formatted.pdf"
    _source(base)
    with pikepdf.open(base) as pdf:
        pdf.pages[0].contents_add(prefix + b"\n", prepend=True)
        pdf.save(source)
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    chosen = _amount_target(listing, "February")
    with pytest.raises(ValueError, match=error):
        edit_copy_preview({"path": str(source), "pageIndex": 0, "targetId": chosen["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00"})


def _with_graphics_state(tmp_path: Path, state, *, resource: str = "GS7", operator: str = "GS7") -> Path:
    base, source = tmp_path / "plain.pdf", tmp_path / "state.pdf"
    _source(base)
    with pikepdf.open(base) as pdf:
        page = pdf.pages[0].obj
        if state is not None:
            page.Resources.ExtGState = Dictionary({f"/{resource}": state})
        page.Contents = pdf.make_stream(f"/{operator} gs\n".encode() + page.Contents.read_bytes())
        pdf.save(source)
    return source


def _preview_second_amount(source: Path) -> dict:
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    chosen = _amount_target(listing, "February")
    return {"path": str(source), "pageIndex": 0, "targetId": chosen["id"],
            "expectedSha256": listing["sha256"], "replacement": "8,275.00"}


def test_same_page_continue_admits_opaque_normal_graphics_state_by_content(tmp_path):
    # The state's name and origin are arbitrary; only its dictionary content is proven.
    state = Dictionary(Type=Name.ExtGState, BM=Name.Normal, CA=1, ca=1.0)
    source = _with_graphics_state(tmp_path, state, resource="Arbitrary", operator="Arbitrary")
    spec = _preview_second_amount(source)
    preview = edit_copy_preview(spec)
    first = tmp_path / "first.pdf"
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(first)})
    # The next edit on the same page proceeds past the page's graphics state.
    listing = edit_copy_targets({"path": str(first), "pageIndex": 0})
    other = next(t for t in listing["targets"] if t["text"] == "8,175.00" and "January" in t["row"])
    second = {"path": str(first), "pageIndex": 0, "targetId": other["id"],
              "expectedSha256": listing["sha256"], "replacement": "8,375.00"}
    final = tmp_path / "second.pdf"
    again = edit_copy_preview(second)
    edit_copy_apply({**second, "previewId": again["previewId"], "output": str(final)})
    assert {"8,275.00", "8,375.00"} <= {t["text"] for t in
                                        edit_copy_targets({"path": str(final), "pageIndex": 0})["targets"]}


@pytest.mark.parametrize("name, state, kwargs", [
    ("multiply", Dictionary(Type=Name.ExtGState, BM=Name.Multiply, CA=1, ca=1), {}),
    ("unknown-blend", Dictionary(BM=Name.Bogus, CA=1, ca=1), {}),
    ("blend-array", Dictionary(BM=Array([Name.Normal]), CA=1, ca=1), {}),
    ("blend-string", Dictionary(BM=String("Normal"), CA=1, ca=1), {}),
    ("blend-missing", Dictionary(CA=1, ca=1), {}),
    ("fill-translucent", Dictionary(BM=Name.Normal, CA=1, ca=0.5), {}),
    ("stroke-translucent", Dictionary(BM=Name.Normal, CA=0.99, ca=1), {}),
    ("fill-missing", Dictionary(BM=Name.Normal, CA=1), {}),
    ("stroke-missing", Dictionary(BM=Name.Normal, ca=1), {}),
    ("opacity-wrong-type", Dictionary(BM=Name.Normal, CA=1, ca=Name.One), {}),
    ("opacity-boolean", Dictionary(BM=Name.Normal, CA=True, ca=1), {}),
    ("soft-mask", Dictionary(BM=Name.Normal, CA=1, ca=1, SMask=Name("/None")), {}),
    ("extra-state", Dictionary(BM=Name.Normal, CA=1, ca=1, LW=3), {}),
    ("wrong-type", Dictionary(Type=Name.Font, BM=Name.Normal, CA=1, ca=1), {}),
    ("not-a-dictionary", Name.Normal, {}),
    ("unknown-resource", Dictionary(BM=Name.Normal, CA=1, ca=1), {"operator": "Elsewhere"}),
    ("no-resource-table", None, {}),
])
def test_same_page_graphics_state_other_than_opaque_normal_still_refuses(tmp_path, name, state, kwargs):
    source = _with_graphics_state(tmp_path, state, **kwargs)
    with pytest.raises(ValueError, match="graphics state"):
        edit_copy_preview(_preview_second_amount(source))


def test_expansion_into_reversed_annotation_rectangle_is_refused(tmp_path):
    base, covered = tmp_path / "plain.pdf", tmp_path / "edge.pdf"
    canvas = Canvas(str(base), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(100, 250, "100")
    canvas.save()
    with pikepdf.open(base) as pdf:
        pdf.pages[0].obj.Annots = Array([pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([130, 260, 122, 250])))])
        pdf.save(covered)
    listing = edit_copy_targets({"path": str(covered), "pageIndex": 0})
    target = next(t for t in listing["targets"] if t["text"] == "100")
    with pytest.raises(ValueError, match="annotation overlaps"):
        edit_copy_preview({"path": str(covered), "pageIndex": 0, "targetId": target["id"],
                           "expectedSha256": listing["sha256"], "replacement": "1000"})


def test_covered_clipped_and_misnamed_subset_targets_refuse(tmp_path):
    covered = tmp_path / "covered.pdf"
    canvas = Canvas(str(covered), pagesize=(500, 400), invariant=1)
    canvas.drawString(330, 250, "8,175.00")
    canvas.setFillColorRGB(1, 1, 1)
    canvas.rect(325, 245, 95, 20, stroke=0, fill=1)  # Later opaque paint hides the amount.
    canvas.save()
    listing = edit_copy_targets({"path": str(covered), "pageIndex": 0})
    target = next(item for item in listing["targets"] if item["text"] == "8,175.00")
    with pytest.raises(ValueError, match="later drawing object"):
        edit_copy_preview({"path": str(covered), "pageIndex": 0, "targetId": target["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00"})

    clipped = tmp_path / "clipped.pdf"
    canvas = Canvas(str(clipped), pagesize=(500, 400), invariant=1)
    path = canvas.beginPath()
    path.rect(0, 0, 350, 400)
    canvas.clipPath(path, stroke=0, fill=0)
    canvas.drawString(330, 250, "8,175.00")
    canvas.save()
    listing = edit_copy_targets({"path": str(clipped), "pageIndex": 0})
    target = next(item for item in listing["targets"] if item["text"] == "8,175.00")
    with pytest.raises(ValueError, match="clipping"):
        edit_copy_preview({"path": str(clipped), "pageIndex": 0, "targetId": target["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00"})

    vera = tmp_path / "subset-vera.pdf"
    misnamed = tmp_path / "misnamed.pdf"
    _source(vera, vera=True)
    with pikepdf.open(vera) as pdf:
        fonts = pdf.pages[0].obj[Name("/Resources")][Name("/Font")]
        subset = next(font for font in fonts.values() if Name("/ToUnicode") in font)
        subset[Name("/BaseFont")] = Name("/ABCDEF+Helvetica")
        pdf.save(misnamed)
    assert not any(item["text"] == "8,175.00" for item in
                   edit_copy_targets({"path": str(misnamed), "pageIndex": 0})["targets"])
    original = edit_copy_targets({"path": str(vera), "pageIndex": 0})
    target = _amount_target(original, "February")
    with pytest.raises(ValueError, match="no glyph"):
        edit_copy_preview({"path": str(vera), "pageIndex": 0, "targetId": target["id"],
                           "expectedSha256": original["sha256"], "replacement": "♛8,275.00"})


def test_opt_in_regular_embedded_subset_is_local_and_restorable(tmp_path):
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    if not font_path.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerSubsetLiberation", str(font_path)))
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerSubsetLiberation", 15)
    for y, label in ((300, "January invoice"), (250, "February receipt")):
        canvas.drawString(64, y, label)
        canvas.drawString(360, y, "8,175.00")
    canvas.showPage()
    canvas.drawString(64, 250, "Untouched control page")
    canvas.save()
    original = source.read_bytes()
    normal = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert normal["targets"] == []
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    february = _amount_target(listing, "February")
    assert february["fontStrategy"] == "substitute-vera"
    assert february["sourceFont"].endswith("+LiberationSans")
    assert february["replacementFont"] == "Bitstream Vera Sans"
    spec = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
            "targetId": february["id"], "replacement": "8,275.00",
            "fontStrategy": "substitute-vera"}
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({k: v for k, v in spec.items() if k != "fontStrategy"})
    with pytest.raises(ValueError, match="only for replacement"):
        edit_copy_preview({**spec, "operation": "remove", "replacement": None})
    preview = edit_copy_preview(spec)
    assert {key: preview[key] for key in ("fontStrategy", "sourceFont", "replacementFont")} == {
        key: february[key] for key in ("fontStrategy", "sourceFont", "replacementFont")}
    assert preview["beforeImage"] != preview["afterImage"]
    from workpaper_engine import edit_copy
    pinned_font = edit_copy._vera_font
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(edit_copy, "_vera_font", lambda: (*pinned_font()[:2], "f" * 64))
    try:
        with pytest.raises(ValueError, match="preview changed"):
            edit_copy_apply({**spec, "previewId": preview["previewId"],
                             "output": str(tmp_path / "changed-font.pdf")})
    finally:
        monkeypatch.undo()
    assert not (tmp_path / "changed-font.pdf").exists()
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "8,375.00", "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert applied["previewId"] == preview["previewId"]
    assert output.exists() and source.read_bytes() == original
    assert _words(output, 0).count("8,175.00") == 1
    assert _words(output, 0).count("8,275.00") == 1
    assert _pixels(output, 1) == _pixels(source, 1)
    with pdfium.PdfDocument(source) as prior_pdf, pdfium.PdfDocument(output) as edited_pdf:
        prior_image = prior_pdf[0].render(scale=2).to_pil().convert("RGB")
        edited_image = edited_pdf[0].render(scale=2).to_pil().convert("RGB")
        delta = ImageChops.difference(prior_image, edited_image).getbbox()
        assert delta is not None
        x0, y0, x1, y1 = february["rect"]
        assert x0 * prior_image.width - 20 <= delta[0] <= delta[2] <= x1 * prior_image.width + 55
        assert y0 * prior_image.height - 20 <= delta[1] <= delta[3] <= y1 * prior_image.height + 20
    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["parentSha256"] == listing["sha256"] and record["actor"] == "agent"
        expected_vera = sha256((Path(reportlab.__file__).parent / "fonts" / "Vera.ttf").read_bytes()).hexdigest()
        embedded_programs = [sha256(desc.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                             for font in pdf.pages[0].obj.Resources.Font.values()
                             for desc in font.get(Name("/DescendantFonts"), [])
                             if Name("/FontFile2") in desc.FontDescriptor]
        assert expected_vera in embedded_programs
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]


def test_opt_in_bold_subset_preserves_other_occurrence_and_exact_restore(tmp_path, monkeypatch):
    bold_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Bold.ttf"
    regular_path = bold_path.with_name("LiberationSans-Regular.ttf")
    if not bold_path.exists() or not regular_path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerBoldSubsetPositive", str(bold_path)))
    pdfmetrics.registerFont(TTFont("LedgerRegularControl", str(regular_path)))
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    for face in ("LedgerRegularControl", "LedgerBoldSubsetPositive"):
        canvas.setFont(face, 15)
        for y, label in ((300, "January invoice"), (250, "February receipt")):
            canvas.drawString(64, y, label)
            canvas.drawString(360, y, "8,175.00")
        canvas.showPage()
    canvas.save()
    original = source.read_bytes()
    assert edit_copy_targets({"path": str(source), "pageIndex": 1})["targets"] == []
    regular = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    assert _amount_target(regular, "February")["replacementFont"] == "Bitstream Vera Sans"
    listing = edit_copy_targets({"path": str(source), "pageIndex": 1,
                                 "fontStrategy": "substitute-vera"})
    chosen = _amount_target(listing, "February")
    assert chosen["sourceFont"].endswith("+LiberationSans-Bold")
    assert chosen["replacementFont"] == "Bitstream Vera Sans Bold"
    request = {"path": str(source), "pageIndex": 1, "expectedSha256": listing["sha256"],
               "targetId": chosen["id"], "replacement": "8,275.00", "fontStrategy": "substitute-vera"}
    preview = edit_copy_preview(request)
    assert preview["sourceFont"] == chosen["sourceFont"]
    assert preview["replacementFont"] == chosen["replacementFont"]
    assert preview["beforeImage"] != preview["afterImage"]
    from workpaper_engine import edit_copy
    pinned = edit_copy._vera_bold_font
    monkeypatch.setattr(edit_copy, "_vera_bold_font", lambda: (*pinned()[:2], "f" * 64))
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**request, "previewId": preview["previewId"],
                         "output": str(tmp_path / "changed-font.pdf")})
    monkeypatch.undo()
    assert not (tmp_path / "changed-font.pdf").exists()
    applied = edit_copy_apply({**request, "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert applied["replacementFont"] == "Bitstream Vera Sans Bold"
    assert source.read_bytes() == original
    assert _pixels(source, 0) == _pixels(output, 0)
    assert _words(output, 1).count("8,175.00") == 1
    assert _words(output, 1).count("8,275.00") == 1
    with pdfium.PdfDocument(source) as prior_pdf, pdfium.PdfDocument(output) as edited_pdf:
        delta = ImageChops.difference(prior_pdf[1].render(scale=2).to_pil().convert("RGB"),
                                      edited_pdf[1].render(scale=2).to_pil().convert("RGB")).getbbox()
        assert delta is not None
        left, top, right, bottom = chosen["rect"]
        assert left * 1000 - 20 <= delta[0] <= delta[2] <= right * 1000 + 55
        assert top * 800 - 20 <= delta[1] <= delta[3] <= bottom * 800 + 20
    with pikepdf.open(output) as pdf:
        assert read_edit_provenance(pdf)["actor"] == "agent"
        expected_bold = sha256((Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf").read_bytes()).hexdigest()
        programs = [sha256(desc.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                    for font in pdf.pages[1].obj.Resources.Font.values()
                    for desc in font.get(Name("/DescendantFonts"), [])
                    if Name("/FontFile2") in desc.FontDescriptor]
        assert expected_bold in programs
    restored_result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                         "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and restored_result["outputSha256"] == listing["sha256"]


def test_bold_substitution_refuses_style_spoof_and_duplicate_font_alias(tmp_path):
    bold_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Bold.ttf"
    regular_path = bold_path.with_name("LiberationSans-Regular.ttf")
    if not bold_path.exists() or not regular_path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerBoldStyleCheck", str(bold_path)))
    pdfmetrics.registerFont(TTFont("LedgerRegularStyleCheck", str(regular_path)))
    bold, regular = tmp_path / "bold.pdf", tmp_path / "regular.pdf"
    for path, face in ((bold, "LedgerBoldStyleCheck"), (regular, "LedgerRegularStyleCheck")):
        canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
        canvas.setFont(face, 15)
        canvas.drawString(64, 250, "Amount 8,175.00")
        canvas.save()
    duplicate = tmp_path / "duplicate-bold-alias.pdf"
    with pikepdf.open(bold) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values() if Name("/FontDescriptor") in font)
        pdf.pages[0].obj.Resources.Font[Name("/DuplicateBold")] = subset
        pdf.save(duplicate)
    assert edit_copy_targets({"path": str(duplicate), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
    fake_bold = tmp_path / "regular-pretends-bold.pdf"
    with pikepdf.open(regular) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values() if Name("/FontDescriptor") in font)
        subset.BaseFont = Name("/AAAAAA+LiberationSans-Bold")
        subset.FontDescriptor.FontName = Name("/AAAAAA+LiberationSans-Bold")
        subset.FontDescriptor.Flags = 262148
        subset.FontDescriptor.StemV = 165
        pdf.save(fake_bold)
    assert edit_copy_targets({"path": str(fake_bold), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
    fake_regular = tmp_path / "bold-pretends-regular.pdf"
    with pikepdf.open(bold) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values() if Name("/FontDescriptor") in font)
        subset.BaseFont = Name("/AAAAAA+LiberationSans")
        subset.FontDescriptor.FontName = Name("/AAAAAA+LiberationSans")
        subset.FontDescriptor.Flags = 4
        subset.FontDescriptor.StemV = 87
        pdf.save(fake_regular)
    assert edit_copy_targets({"path": str(fake_regular), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []

    other_bold = tmp_path / "different-bold-program-same-name.pdf"
    pdfmetrics.registerFont(TTFont("LedgerOtherBoldProgram", str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf")))
    canvas = Canvas(str(other_bold), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerOtherBoldProgram", 15)
    canvas.drawString(64, 250, "Amount 8,175.00")
    canvas.save()
    disguised = tmp_path / "different-bold-program-disguised.pdf"
    with pikepdf.open(other_bold) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values() if Name("/FontDescriptor") in font)
        subset.BaseFont = Name("/AAAAAA+LiberationSans-Bold")
        subset.FontDescriptor.FontName = Name("/AAAAAA+LiberationSans-Bold")
        pdf.save(disguised)
    assert edit_copy_targets({"path": str(disguised), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []

    for suffix in ("SemiBold", "NarrowBold", "OutlineBold", "Arial,Bold"):
        styled = tmp_path / f"claimed-{suffix}.pdf"
        with pikepdf.open(bold) as pdf:
            subset = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                          if Name("/FontDescriptor") in font)
            subset.BaseFont = Name(f"/AAAAAA+LiberationSans-{suffix}")
            subset.FontDescriptor.FontName = subset.BaseFont
            pdf.save(styled)
        assert edit_copy_targets({"path": str(styled), "pageIndex": 0,
                                  "fontStrategy": "substitute-vera"})["targets"] == []

    faux_bold = tmp_path / "fill-and-stroke.pdf"
    canvas = Canvas(str(faux_bold), pagesize=(500, 400), invariant=1)
    word = canvas.beginText(64, 250)
    word.setFont("LedgerBoldStyleCheck", 15)
    word.setTextRenderMode(2)  # PDF fill and stroke, not a simple intrinsic bold face.
    word.textOut("Amount 8,175.00")
    canvas.drawText(word)
    canvas.save()
    assert edit_copy_targets({"path": str(faux_bold), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []


def test_mixed_type1_compact_resources_do_not_exhaust_bold_subset_budget(tmp_path):
    bold_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Bold.ttf"
    if not bold_path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerMixedBold", str(bold_path)))
    source, mixed = tmp_path / "source.pdf", tmp_path / "mixed.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 12)  # Real Type1 text remains on this page.
    canvas.drawString(64, 300, "Regular control")
    canvas.setFont("LedgerMixedBold", 15)
    canvas.drawString(64, 250, "Bold amount 8,175.00")
    canvas.save()
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        for index in range(40):
            fonts[Name(f"/UnusedC{index}")] = pdf.make_indirect(Dictionary(
                Type=Name.Font, Subtype=Name.Type1C,
                BaseFont=Name(f"/ABCDEF+UnusedCompact{index}")))
        pdf.save(mixed)
    listing = edit_copy_targets({"path": str(mixed), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    assert [item["text"] for item in listing["targets"]] == ["Regular control", "Bold amount 8,175.00"]
    assert "fontStrategy" not in listing["targets"][0]
    assert listing["targets"][1]["replacementFont"] == "Bitstream Vera Sans Bold"


def test_bold_intrinsic_width_weight_and_descriptor_forcebold_policy(tmp_path):
    from workpaper_engine import edit_copy
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Bold.ttf"
    if not font_path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    original_font = font_path.read_bytes()
    count = struct.unpack_from(">H", original_font, 4)[0]
    tables = {tag: offset for tag, _, offset, _ in
              (struct.unpack_from(">4sIII", original_font, 12 + 16 * index) for index in range(count))}
    os2 = tables[b"OS/2"]
    assert edit_copy._truetype_face(original_font) == "bold"
    assert edit_copy._truetype_names(original_font) == ("LiberationSans-Bold", "Bold")
    for offset, value in ((os2 + 4, 600), (os2 + 4, 800), (os2 + 6, 4), (os2 + 6, 6)):
        changed = bytearray(original_font)
        struct.pack_into(">H", changed, offset, value)
        assert edit_copy._truetype_face(changed) is None
    for bit in (0, 1, 2, 3, 4, 9):
        changed = bytearray(original_font)
        selection = struct.unpack_from(">H", changed, os2 + 62)[0]
        struct.pack_into(">H", changed, os2 + 62, selection | (1 << bit))
        assert edit_copy._truetype_face(changed) is None

    pdfmetrics.registerFont(TTFont("LedgerNoForceBold", str(font_path)))
    source, no_force = tmp_path / "source.pdf", tmp_path / "no-force-bold.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerNoForceBold", 15)
    canvas.drawString(64, 250, "Amount 8,175.00")
    canvas.save()
    with pikepdf.open(source) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values() if Name("/FontDescriptor") in font)
        assert int(subset.FontDescriptor.Flags) & 0x40000
        subset.FontDescriptor.Flags = int(subset.FontDescriptor.Flags) & ~0x40000
        pdf.save(no_force)
    listing = edit_copy_targets({"path": str(no_force), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    assert len(listing["targets"]) == 1
    target = listing["targets"][0]
    assert target["replacementFont"] == "Bitstream Vera Sans Bold"
    request = {"path": str(no_force), "pageIndex": 0, "targetId": target["id"],
               "expectedSha256": listing["sha256"], "replacement": "Amount 8,275.00",
               "fontStrategy": "substitute-vera"}
    assert edit_copy_preview(request)["replacementFont"] == "Bitstream Vera Sans Bold"


def test_intrinsic_regular_names_fail_closed_when_present_but_contradictory():
    from workpaper_engine import edit_copy
    path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    if not path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    original = path.read_bytes()
    assert edit_copy._truetype_face(original) == "regular"
    assert edit_copy._truetype_names(original) == ("LiberationSans", "Regular")
    count = struct.unpack_from(">H", original, 4)[0]
    table = next((offset, length) for tag, _, offset, length in
                 (struct.unpack_from(">4sIII", original, 12 + 16 * index) for index in range(count))
                 if tag == b"name")
    os2 = next(offset for tag, _, offset, _ in
               (struct.unpack_from(">4sIII", original, 12 + 16 * index) for index in range(count))
               if tag == b"OS/2")
    medium = bytearray(original)
    struct.pack_into(">H", medium, os2 + 4, 500)
    assert edit_copy._truetype_face(medium) is None
    for bit in (0, 1, 2, 3, 4, 9):
        marked = bytearray(original)
        selection = struct.unpack_from(">H", marked, os2 + 62)[0]
        struct.pack_into(">H", marked, os2 + 62, selection | (1 << bit))
        assert edit_copy._truetype_face(marked) is None
    table_start, _ = table
    _, record_count, strings = struct.unpack_from(">HHH", original, table_start)
    contradictory = bytearray(original)
    for index in range(record_count):
        platform, _, _, name_id, size, start = struct.unpack_from(
            ">HHHHHH", original, table_start + 6 + 12 * index)
        if name_id == 6 and platform == 1 and size >= 2:
            contradictory[table_start + strings + start] = ord("X")
            break
    else:
        pytest.fail("The bundled regular font has no Mac PostScript name record")
    assert edit_copy._truetype_names(contradictory) is None
    malformed = bytearray(original)
    struct.pack_into(">H", malformed, table_start + 4, 0xFFFF)
    assert edit_copy._truetype_names(malformed) is None
    no_name_table = bytearray(original)
    name_record = next(12 + 16 * index for index in range(count)
                       if struct.unpack_from(">4s", original, 12 + 16 * index)[0] == b"name")
    no_name_table[name_record:name_record + 4] = b"omit"
    assert edit_copy._truetype_names(no_name_table) == (None, None)


def test_attempted_font_bytes_are_bounded_before_invalid_style_decoding(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    bold_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Bold.ttf"
    if not bold_path.exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerDecodeBudgetBold", str(bold_path)))
    source, inflated = tmp_path / "source.pdf", tmp_path / "inflated.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerDecodeBudgetBold", 15)
    canvas.drawString(64, 250, "Amount 8,175.00")
    canvas.save()
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        original = next(font for font in fonts.values() if Name("/FontDescriptor") in font)
        original.FontDescriptor.FontFile2[Name("/Length1")] = 1_900_000
        for index in range(5):
            copy = Dictionary(original)
            copy[Name("/BaseFont")] = Name(f"/ABCDEF+BudgetBold{index}")
            copy[Name("/FontDescriptor")] = Dictionary(original.FontDescriptor)
            copy.FontDescriptor.FontName = copy.BaseFont
            fonts[Name(f"/Budget{index}")] = copy
        pdf.save(inflated)
    attempts = 0
    def rejected_program(_stream):
        nonlocal attempts
        attempts += 1
        return None
    monkeypatch.setattr(edit_copy, "_decoded_font_digest", rejected_program)
    assert edit_copy._substitution_fonts(inflated.read_bytes(), 0) == {}
    assert attempts == 4  # The fifth 1.9 MiB claim would exceed 8 MiB.


def test_substitution_refuses_same_name_with_different_or_identical_font_program(tmp_path, monkeypatch):
    """A font name cannot stand in for the actual selected TrueType program."""
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    if not font_path.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerMixedLiberation", str(font_path)))
    pdfmetrics.registerFont(TTFont("LedgerMixedVera", str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    source = tmp_path / "mixed-fonts.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerMixedLiberation", 15)
    canvas.drawString(64, 300, "January invoice 8,175.00")
    canvas.setFont("LedgerMixedVera", 15)
    canvas.drawString(64, 250, "February receipt 8,175.00")
    canvas.save()
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        liberation = next(font for font in fonts.values() if "LiberationSans" in str(font.BaseFont))
        vera = next(font for font in fonts.values() if "BitstreamVera" in str(font.BaseFont))
        assert liberation.FontDescriptor.FontFile2.read_bytes() != vera.FontDescriptor.FontFile2.read_bytes()
        expected_programs = [sha256(font.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                             for font in (liberation, vera)]
        # The Vera drawing object now reports the same unprefixed PDFium name
        # as the regular Liberation subset, despite using different bytes.
        vera.BaseFont = Name("/LiberationSans")
        vera.FontDescriptor.FontName = Name("/LiberationSans")
        mixed = tmp_path / "unprefixed-same-name.pdf"
        pdf.save(mixed)
    with pdfium.PdfDocument(str(mixed)) as document:
        objects = list(document[0].get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1))
        names = [obj.get_font().get_base_name() for obj in objects]
        assert names == ["LiberationSans", "LiberationSans"]
        actual_programs = []
        for obj in objects:
            font = obj.get_font().raw
            size = ctypes.c_size_t(0)
            assert raw.FPDFFont_GetFontData(font, None, 0, ctypes.byref(size))
            data = (ctypes.c_ubyte * size.value)()
            copied = ctypes.c_size_t(0)
            assert raw.FPDFFont_GetFontData(font, data, size.value, ctypes.byref(copied))
            assert copied.value == size.value
            actual_programs.append(sha256(bytes(data)).hexdigest())
        assert actual_programs == expected_programs
    assert edit_copy_targets({"path": str(mixed), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []

    # Even identical byte programs under two indistinguishable resource aliases
    # cannot identify which resource the selected drawing object used.
    identical = tmp_path / "identical-aliases.pdf"
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        liberation = next(font for font in fonts.values() if "LiberationSans" in str(font.BaseFont))
        fonts[Name("/DuplicateLiberation")] = liberation
        pdf.save(identical)
    identical_targets = edit_copy_targets({"path": str(identical), "pageIndex": 0,
                                           "fontStrategy": "substitute-vera"})["targets"]
    assert not any("January" in item["text"] for item in identical_targets)

    # An unused Type0 font with the same unprefixed name is also ambiguous;
    # its descendant must be included in the page's alias accounting.
    type0_alias = tmp_path / "type0-alias.pdf"
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj.Resources.Font[Name("/UnusedType0")] = pdf.make_indirect(Dictionary(
            Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/LiberationSans"),
            Encoding=Name("/Identity-H"), DescendantFonts=Array([Dictionary(
                Type=Name.Font, Subtype=Name.CIDFontType2,
                BaseFont=Name("/LiberationSans"))])))
        pdf.save(type0_alias)
    type0_targets = edit_copy_targets({"path": str(type0_alias), "pageIndex": 0,
                                       "fontStrategy": "substitute-vera"})["targets"]
    assert not any("January" in item["text"] for item in type0_targets)

    oversized = tmp_path / "oversized-font-length.pdf"
    with pikepdf.open(source) as pdf:
        font = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                    if "LiberationSans" in str(font.BaseFont))
        font.FontDescriptor.FontFile2[Name("/Length1")] = 2_000_001
        pdf.save(oversized)
    oversized_targets = edit_copy_targets({"path": str(oversized), "pageIndex": 0,
                                           "fontStrategy": "substitute-vera"})["targets"]
    assert not any("January" in item["text"] for item in oversized_targets)

    # A PDFium/font-stream mismatch must fail before it can advertise a
    # sourceFont or offer a preview, even for an otherwise admitted subset.
    from workpaper_engine import edit_copy
    monkeypatch.setattr(edit_copy, "_pdfium_font_digest", lambda font, cache: "0" * 64)
    mismatched_targets = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                            "fontStrategy": "substitute-vera"})["targets"]
    assert not any("January" in item["text"] for item in mismatched_targets)


def test_substitution_admits_verified_bold_but_rejects_lying_style_and_wrong_strategy(tmp_path):
    bold = tmp_path / "bold.pdf"
    pdfmetrics.registerFont(TTFont("LedgerSubsetBold", str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf")))
    canvas = Canvas(str(bold), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerSubsetBold", 15)
    canvas.drawString(64, 250, "Styled amount 8,175.00")
    canvas.save()
    bold_targets = edit_copy_targets({"path": str(bold), "pageIndex": 0,
                                      "fontStrategy": "substitute-vera"})["targets"]
    assert len(bold_targets) == 1
    assert bold_targets[0]["replacementFont"] == "Bitstream Vera Sans Bold"
    spoofed = tmp_path / "bold-disguised-as-regular.pdf"
    with pikepdf.open(bold) as pdf:
        subset = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                      if Name("/ToUnicode") in font)
        subset.BaseFont = Name("/AAAAAA+LiberationSans")
        subset.FontDescriptor.FontName = Name("/AAAAAA+LiberationSans")
        subset.FontDescriptor.Flags = 4
        subset.FontDescriptor.ItalicAngle = 0
        subset.FontDescriptor.StemV = 87
        pdf.save(spoofed)
    assert edit_copy_targets({"path": str(spoofed), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
    with pytest.raises(ValueError, match="strategy"):
        edit_copy_targets({"path": str(bold), "pageIndex": 0, "fontStrategy": "auto"})

    regular = tmp_path / "regular.pdf"
    _source(regular, vera=True)
    exact = edit_copy_targets({"path": str(regular), "pageIndex": 0})
    flagged = edit_copy_targets({"path": str(regular), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    assert [item["id"] for item in exact["targets"]] == [item["id"] for item in flagged["targets"]]
    assert not any("fontStrategy" in item for item in flagged["targets"])
    target = _amount_target(exact, "February")
    request = {"path": str(regular), "pageIndex": 0, "expectedSha256": exact["sha256"],
               "targetId": target["id"], "replacement": "8,275.00", "fontStrategy": "substitute-vera"}
    with pytest.raises(ValueError, match="original font"):
        edit_copy_preview(request)


def test_substitution_refuses_invisible_original_and_non_lookalike_metrics(tmp_path):
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    if not font_path.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerSubsetVisibleCheck", str(font_path)))
    invisible = tmp_path / "white-on-white.pdf"
    canvas = Canvas(str(invisible), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerSubsetVisibleCheck", 15)
    canvas.setFillColorRGB(1, 1, 1)
    canvas.drawString(64, 250, "8,175.00")
    canvas.save()
    listing = edit_copy_targets({"path": str(invisible), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    target = listing["targets"][0]
    with pytest.raises(ValueError, match="not visibly printed"):
        edit_copy_preview({"path": str(invisible), "pageIndex": 0,
                           "fontStrategy": "substitute-vera", "targetId": target["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00"})

    visible = tmp_path / "visible.pdf"
    canvas = Canvas(str(visible), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerSubsetVisibleCheck", 15)
    canvas.drawString(64, 250, "8,175.00")
    canvas.save()
    listing = edit_copy_targets({"path": str(visible), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    with pytest.raises(ValueError, match="metrics differ"):
        edit_copy_preview({"path": str(visible), "pageIndex": 0,
                           "fontStrategy": "substitute-vera", "targetId": listing["targets"][0]["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00 USD extended"})


def _italic_subset_fixture(path: Path) -> None:
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    for name, filename in (("LedgerItalicSource", "LiberationSans-Italic.ttf"),
                           ("LedgerRegularControl", "LiberationSans-Regular.ttf"),
                           ("LedgerBoldControl", "LiberationSans-Bold.ttf")):
        pdfmetrics.registerFont(TTFont(name, str(fonts / filename)))
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerItalicSource", 15)
    for y, label in ((300, "January invoice"), (250, "February receipt")):
        canvas.drawString(64, y, label)
        canvas.drawString(350, y, "8,175.00")
    canvas.setFont("LedgerRegularControl", 14)
    canvas.drawString(64, 175, "Regular 8,175.00")
    canvas.setFont("LedgerBoldControl", 14)
    canvas.drawString(64, 135, "Bold 8,175.00")
    canvas.showPage()
    canvas.setFont("Helvetica", 12)
    canvas.drawString(64, 250, "Untouched control page")
    canvas.save()


def _bold_italic_subset_fixture(path: Path) -> None:
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    for name, filename in (("LedgerBoldItalicSource", "LiberationSans-BoldItalic.ttf"),
                           ("LedgerBIRegularControl", "LiberationSans-Regular.ttf"),
                           ("LedgerBIBoldControl", "LiberationSans-Bold.ttf"),
                           ("LedgerBIItalicControl", "LiberationSans-Italic.ttf")):
        pdfmetrics.registerFont(TTFont(name, str(fonts / filename)))
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerBoldItalicSource", 15)
    for y, label in ((300, "January invoice"), (250, "February receipt")):
        canvas.drawString(64, y, label)
        canvas.drawString(350, y, "8,175.00")
    for y, name, label in ((175, "LedgerBIRegularControl", "Regular"),
                           (135, "LedgerBIBoldControl", "Bold"),
                           (95, "LedgerBIItalicControl", "Italic")):
        canvas.setFont(name, 14)
        canvas.drawString(64, y, f"{label} 8,175.00")
    canvas.showPage()
    canvas.setFont("Helvetica", 12)
    canvas.drawString(64, 250, "Untouched control page")
    canvas.save()


def _bundled_bold_italic_fixture(path: Path) -> None:
    font_path = Path(reportlab.__file__).parent / "fonts" / "VeraBI.ttf"
    pdfmetrics.registerFont(TTFont("LedgerBundledBoldItalic", str(font_path)))
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerBundledBoldItalic", 15)
    for y, label in ((300, "January invoice"), (250, "February receipt")):
        canvas.drawString(64, y, label)
        canvas.drawString(350, y, "8,175.00")
    canvas.showPage()
    canvas.setFont("Helvetica", 12)
    canvas.drawString(64, 250, "Untouched control page")
    canvas.save()


def _poppler_page_image(path: Path, page: int, stem: Path) -> Image.Image:
    if not shutil.which("pdftoppm"):
        pytest.skip("Poppler is not installed")
    subprocess.run(["pdftoppm", "-f", str(page + 1), "-l", str(page + 1), "-r", "144",
                    "-singlefile", "-png", str(path), str(stem)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with Image.open(stem.with_suffix(".png")) as image:
        return image.convert("RGB")


def _italic_delta_only_at_target(before: Image.Image, after: Image.Image,
                                 old_rect: list[float], new_rect: list[float]) -> None:
    assert before.size == after.size
    difference = ImageChops.difference(before, after)
    assert difference.getbbox() is not None
    left = max(0, int(min(old_rect[0], new_rect[0]) * before.width) - 8)
    top = max(0, int(min(old_rect[1], new_rect[1]) * before.height) - 8)
    right = min(before.width, int(max(old_rect[2], new_rect[2]) * before.width) + 9)
    bottom = min(before.height, int(max(old_rect[3], new_rect[3]) * before.height) + 9)
    assert difference.crop((left, top, right, bottom)).getbbox() is not None
    difference.paste((0, 0, 0), (left, top, right, bottom))
    assert difference.getbbox() is None


def test_opt_in_italic_subset_duplicate_and_mixed_controls_roundtrip(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    if not all((fonts / name).exists() for name in
               ("LiberationSans-Italic.ttf", "LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf")):
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    _italic_subset_fixture(source)
    original = source.read_bytes()
    assert edit_copy_targets({"path": str(source), "pageIndex": 0})["targets"] == []
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    selected = _amount_target(listing, "February")
    assert selected["sourceFont"].endswith("+LiberationSans-Italic")
    assert selected["replacementFont"] == "Bitstream Vera Sans Oblique"
    assert any(item.get("replacementFont") == "Bitstream Vera Sans" for item in listing["targets"])
    assert any(item.get("replacementFont") == "Bitstream Vera Sans Bold" for item in listing["targets"])
    with pikepdf.open(source) as pdf:
        font = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                    if "LiberationSans-Italic" in str(font.get(Name("/BaseFont"), "")))
        assert int(font.FontDescriptor.Flags) == 68
        assert float(font.FontDescriptor.ItalicAngle) == -12
    request = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
               "targetId": selected["id"], "replacement": "8,275.00",
               "fontStrategy": "substitute-vera"}
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({key: value for key, value in request.items() if key != "fontStrategy"})
    preview = edit_copy_preview(request)
    assert preview["replacementFont"] == selected["replacementFont"]
    assert preview["beforeImage"] != preview["afterImage"]
    pinned = edit_copy._vera_italic_font
    monkeypatch.setattr(edit_copy, "_vera_italic_font", lambda: (*pinned()[:2], "f" * 64))
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**request, "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong-font.pdf")})
    monkeypatch.undo()
    applied = edit_copy_apply({**request, "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert source.read_bytes() == original
    assert _words(output, 0).count("8,175.00") == 3
    assert _words(output, 0).count("8,275.00") == 1
    assert _pixels(output, 1) == _pixels(source, 1)
    with pikepdf.open(output) as pdf:
        assert read_edit_provenance(pdf)["actor"] == "agent"
        expected = sha256((Path(reportlab.__file__).parent / "fonts" / "VeraIt.ttf").read_bytes()).hexdigest()
        programs = [sha256(desc.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                    for font in pdf.pages[0].obj.Resources.Font.values()
                    for desc in font.get(Name("/DescendantFonts"), [])
                    if Name("/FontFile2") in desc.FontDescriptor]
        assert expected in programs
    new_rect = next(rect for text, rect in edit_copy._final_text_objects(output.read_bytes(), 0)
                    if text == "8,275.00")
    with pdfium.PdfDocument(source) as before_pdf, pdfium.PdfDocument(output) as after_pdf:
        old_image = before_pdf[0].render(scale=2).to_pil().convert("RGB")
        new_image = after_pdf[0].render(scale=2).to_pil().convert("RGB")
        _italic_delta_only_at_target(old_image, new_image, selected["rect"], new_rect)
    _italic_delta_only_at_target(_poppler_page_image(source, 0, tmp_path / "poppler-old"),
                                 _poppler_page_image(output, 0, tmp_path / "poppler-new"),
                                 selected["rect"], new_rect)
    assert ImageChops.difference(_poppler_page_image(source, 1, tmp_path / "poppler-old2"),
                                 _poppler_page_image(output, 1, tmp_path / "poppler-new2")).getbbox() is None
    restored_result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                         "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and restored_result["outputSha256"] == listing["sha256"]


def test_bundled_bold_italic_path_and_unknown_replacement_refusal(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    source, output, restored = (tmp_path / name for name in
                                ("bundled-bi.pdf", "edited.pdf", "restored.pdf"))
    _bundled_bold_italic_fixture(source)
    original = source.read_bytes()
    assert edit_copy_targets({"path": str(source), "pageIndex": 0})["targets"] == []
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    target = _amount_target(listing, "February")
    assert target["replacementFont"] == edit_copy.REPLACEMENT_BOLD_ITALIC_FONT
    request = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
               "targetId": target["id"], "replacement": "8,275.00",
               "fontStrategy": "substitute-vera"}
    with monkeypatch.context() as patch:
        original_objects = edit_copy._objects

        def unexpected_font(*args, **kwargs):
            document, page, textpage, found = original_objects(*args, **kwargs)
            for item, _ in found:
                if item["id"] == target["id"]:
                    item["replacementFont"] = "Unexpected substitute"
            return document, page, textpage, found

        patch.setattr(edit_copy, "_objects", unexpected_font)
        with pytest.raises(ValueError, match="replacement font is unsupported"):
            edit_copy_preview(request)
    preview = edit_copy_preview(request)
    applied = edit_copy_apply({**request, "previewId": preview["previewId"],
                               "output": str(output)})
    assert source.read_bytes() == original
    assert _words(output, 0).count("8,175.00") == 1
    assert _words(output, 0).count("8,275.00") == 1
    assert _pixels(output, 1) == _pixels(source, 1)
    assert restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                              "originalPath": str(source), "output": str(restored)})["outputSha256"] == listing["sha256"]
    assert restored.read_bytes() == original


def test_opt_in_bold_italic_subset_uses_exact_verabi_and_restores(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    if not (fonts / "LiberationSans-BoldItalic.ttf").exists():
        pytest.skip("The installed free bold italic source font is unavailable")
    source, output, restored = (tmp_path / name for name in
                                ("bold-italic-source.pdf", "edited.pdf", "restored.pdf"))
    _bold_italic_subset_fixture(source)
    original = source.read_bytes()
    assert edit_copy_targets({"path": str(source), "pageIndex": 0})["targets"] == []
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    selected = _amount_target(listing, "February")
    assert selected["sourceFont"].endswith("+LiberationSans-BoldItalic")
    assert selected["replacementFont"] == "Bitstream Vera Sans Bold Oblique"
    assert {item.get("replacementFont") for item in listing["targets"]} >= {
        "Bitstream Vera Sans", "Bitstream Vera Sans Bold",
        "Bitstream Vera Sans Oblique", "Bitstream Vera Sans Bold Oblique"}
    with pikepdf.open(source) as pdf:
        font = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                    if "LiberationSans-BoldItalic" in str(font.get(Name("/BaseFont"), "")))
        assert int(font.FontDescriptor.Flags) == 4 | 64 | 0x40000
        assert float(font.FontDescriptor.ItalicAngle) == -12
        assert edit_copy._truetype_face(font.FontDescriptor.FontFile2.read_bytes()) == "bold-italic"
    request = {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
               "targetId": selected["id"], "replacement": "8,275.00",
               "fontStrategy": "substitute-vera"}
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({key: value for key, value in request.items() if key != "fontStrategy"})
    preview = edit_copy_preview(request)
    assert preview["replacementFont"] == selected["replacementFont"]
    assert preview["beforeImage"] != preview["afterImage"]
    with monkeypatch.context() as patch:
        pinned = edit_copy._vera_bold_italic_font
        patch.setattr(edit_copy, "_vera_bold_italic_font", lambda: (*pinned()[:2], "f" * 64))
        with pytest.raises(ValueError, match="preview changed"):
            edit_copy_apply({**request, "previewId": preview["previewId"],
                             "output": str(tmp_path / "wrong-asset.pdf")})
    other = _amount_target(listing, "January")
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**request, "targetId": other["id"],
                         "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong-target.pdf")})
    applied = edit_copy_apply({**request, "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert source.read_bytes() == original
    assert _words(output, 0).count("8,175.00") == 4
    assert _words(output, 0).count("8,275.00") == 1
    assert _pixels(output, 1) == _pixels(source, 1)
    with pikepdf.open(output) as pdf:
        assert read_edit_provenance(pdf)["actor"] == "agent"
        expected = sha256((Path(reportlab.__file__).parent / "fonts" / "VeraBI.ttf").read_bytes()).hexdigest()
        programs = [sha256(desc.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                    for font in pdf.pages[0].obj.Resources.Font.values()
                    for desc in font.get(Name("/DescendantFonts"), [])
                    if Name("/FontFile2") in desc.FontDescriptor]
        assert expected in programs
    new_rect = next(rect for text, rect in edit_copy._final_text_objects(output.read_bytes(), 0)
                    if text == "8,275.00")
    with pdfium.PdfDocument(source) as before_pdf, pdfium.PdfDocument(output) as after_pdf:
        _italic_delta_only_at_target(before_pdf[0].render(scale=2).to_pil().convert("RGB"),
                                     after_pdf[0].render(scale=2).to_pil().convert("RGB"),
                                     selected["rect"], new_rect)
    _italic_delta_only_at_target(_poppler_page_image(source, 0, tmp_path / "poppler-old"),
                                 _poppler_page_image(output, 0, tmp_path / "poppler-new"),
                                 selected["rect"], new_rect)
    assert ImageChops.difference(_poppler_page_image(source, 1, tmp_path / "poppler-old2"),
                                 _poppler_page_image(output, 1, tmp_path / "poppler-new2")).getbbox() is None
    restored_result = restore_edit_copy({"path": str(output),
                                         "expectedSha256": applied["outputSha256"],
                                         "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and restored_result["outputSha256"] == listing["sha256"]


def test_bold_italic_intrinsic_and_pdf_metadata_conflicts_refused(tmp_path):
    from workpaper_engine import edit_copy
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    source_program = fonts / "LiberationSans-BoldItalic.ttf"
    if not source_program.exists():
        pytest.skip("The installed free bold italic source font is unavailable")
    for program in (source_program, Path(reportlab.__file__).parent / "fonts" / "VeraBI.ttf"):
        original = program.read_bytes()
        assert edit_copy._truetype_face(original) == "bold-italic"
        count = struct.unpack_from(">H", original, 4)[0]
        tables = {tag: offset for tag, _, offset, _ in
                  (struct.unpack_from(">4sIII", original, 12 + 16 * index)
                   for index in range(count))}
        head, os2, post = (tables[tag] for tag in (b"head", b"OS/2", b"post"))
        for offset, fmt, value in (
            (head + 44, "H", 2),       # not intrinsically bold
            (os2 + 4, "H", 600),       # semibold is not exact bold
            (os2 + 6, "H", 3),         # condensed
            (os2 + 30, "B", 1),       # serif family class
            (os2 + 33, "B", 2),       # serif PANOSE style
            (os2 + 35, "B", 9),       # monospaced PANOSE proportion
            (os2 + 62, "H", 0x61),    # contradictory Regular bit
            (os2 + 62, "H", 0x221),   # unsupported Oblique bit
            (post + 4, "i", 0),       # no intrinsic slant
            (post + 12, "I", 1),      # fixed pitch
        ):
            changed = bytearray(original)
            struct.pack_into(">" + fmt, changed, offset, value)
            assert edit_copy._truetype_face(changed) is None, (program.name, offset, value)

    source = tmp_path / "source.pdf"
    _bold_italic_subset_fixture(source)
    def selected_font(pdf):
        return next(font for font in pdf.pages[0].obj.Resources.Font.values()
                    if "LiberationSans-BoldItalic" in str(font.get(Name("/BaseFont"), "")))

    for name in ("wrong-angle", "wrong-flags", "wrong-stem", "wrong-font-name",
                 "wrong-program", "missing-unicode", "duplicate-alias",
                 "stroke-mode", "faux-slant"):
        path = tmp_path / f"{name}.pdf"
        with pikepdf.open(source) as pdf:
            font = selected_font(pdf)
            descriptor = font.FontDescriptor
            if name == "wrong-angle":
                descriptor.ItalicAngle = 0
            elif name == "wrong-flags":
                descriptor.Flags = 4 | 0x40000
            elif name == "wrong-stem":
                descriptor.StemV = 30
            elif name == "wrong-font-name":
                descriptor.FontName = Name("/AAAAAA+UnrelatedSans-BoldItalic")
            elif name == "wrong-program":
                bold = next(other for other in pdf.pages[0].obj.Resources.Font.values()
                            if "LiberationSans-Bold" in str(other.get(Name("/BaseFont"), "")) and
                            "BoldItalic" not in str(other.get(Name("/BaseFont"), "")))
                descriptor.FontFile2 = bold.FontDescriptor.FontFile2
            elif name == "missing-unicode":
                del font[Name("/ToUnicode")]
            elif name == "duplicate-alias":
                pdf.pages[0].obj.Resources.Font[Name("/DuplicateBoldItalic")] = font
            else:
                original_content = pdf.pages[0].Contents.read_bytes()
                prefix = b"1 Tr\n" if name == "stroke-mode" else b"1 .2 0 1 0 0 cm\n"
                pdf.pages[0].Contents.write(prefix + original_content)
            pdf.save(path)
        listing = edit_copy_targets({"path": str(path), "pageIndex": 0,
                                     "fontStrategy": "substitute-vera"})
        assert not any(item.get("replacementFont") == "Bitstream Vera Sans Bold Oblique"
                       for item in listing["targets"]), name


def test_italic_substitution_requires_proportional_sans_serif_program():
    from workpaper_engine import edit_copy
    path = Path(reportlab.__file__).parent / "fonts" / "VeraIt.ttf"
    original = path.read_bytes()
    count = struct.unpack_from(">H", original, 4)[0]
    tables = {tag: offset for tag, _, offset, _ in
              (struct.unpack_from(">4sIII", original, 12 + 16 * index) for index in range(count))}
    os2, post = tables[b"OS/2"], tables[b"post"]
    assert edit_copy._truetype_face(original) == "italic"
    for offset, fmt, value in ((os2 + 30, "B", 1), (os2 + 30, "B", 0),
                               (os2 + 32, "B", 3), (os2 + 33, "B", 2),
                               (os2 + 33, "B", 14), (os2 + 35, "B", 7),
                               (os2 + 35, "B", 9), (post + 12, "I", 1),
                               (os2 + 62, "H", 0x41)):
        changed = bytearray(original)
        struct.pack_into(">" + fmt, changed, offset, value)
        assert edit_copy._truetype_face(changed) is None


def test_italic_subset_refuses_false_style_angle_shear_and_near_ink(tmp_path):
    from workpaper_engine import edit_copy
    fonts = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
    if not (fonts / "LiberationSans-Italic.ttf").exists():
        pytest.skip("The existing pdfjs standard fonts package is not installed")
    assert edit_copy._truetype_face((fonts / "LiberationSans-Italic.ttf").read_bytes()) == "italic"
    assert edit_copy._truetype_face((Path(reportlab.__file__).parent / "fonts" / "VeraIt.ttf").read_bytes()) == "italic"
    bold_italic = fonts / "LiberationSans-BoldItalic.ttf"
    if bold_italic.exists():
        assert edit_copy._truetype_face(bold_italic.read_bytes()) == "bold-italic"
    source = tmp_path / "italic.pdf"
    _italic_subset_fixture(source)
    for name, angle, flags in (("wrong-angle", 0, 68), ("wrong-flags", -12, 4),
                               ("wrong-program-name", -12, 68)):
        path = tmp_path / f"{name}.pdf"
        with pikepdf.open(source) as pdf:
            font = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                        if "LiberationSans-Italic" in str(font.get(Name("/BaseFont"), "")))
            font.FontDescriptor.ItalicAngle = angle
            font.FontDescriptor.Flags = flags
            if name == "wrong-program-name":
                font.BaseFont = Name("/AAAAAA+UnrelatedSans-Italic")
                font.FontDescriptor.FontName = font.BaseFont
            pdf.save(path)
        listing = edit_copy_targets({"path": str(path), "pageIndex": 0,
                                     "fontStrategy": "substitute-vera"})
        assert not any(item.get("sourceFont", "").endswith("+LiberationSans-Italic")
                       for item in listing["targets"])
    pdfmetrics.registerFont(TTFont("LedgerItalicShear", str(fonts / "LiberationSans-Italic.ttf")))
    shear = tmp_path / "sheared.pdf"
    canvas = Canvas(str(shear), pagesize=(500, 400), invariant=1)
    canvas.transform(1, 0, .2, 1, 0, 0)
    canvas.setFont("LedgerItalicShear", 15)
    canvas.drawString(64, 250, "8,175.00")
    canvas.save()
    assert edit_copy_targets({"path": str(shear), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
    rotated = tmp_path / "rotated-text.pdf"
    canvas = Canvas(str(rotated), pagesize=(500, 400), invariant=1)
    canvas.translate(250, 200)
    canvas.rotate(90)
    canvas.setFont("LedgerItalicShear", 15)
    canvas.drawString(0, 0, "8,175.00")
    canvas.save()
    assert edit_copy_targets({"path": str(rotated), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    selected = _amount_target(listing, "February")
    with pytest.raises(ValueError, match="metrics differ"):
        edit_copy_preview({"path": str(source), "pageIndex": 0,
                           "fontStrategy": "substitute-vera", "targetId": selected["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00 near neighboring ink"})

    near = tmp_path / "near-ink.pdf"
    canvas = Canvas(str(near), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerItalicShear", 15)
    canvas.drawString(200, 250, "8,175.00")
    canvas.setFont("Helvetica", 11)
    canvas.drawString(263, 250, "Neighbor")
    canvas.save()
    listing = edit_copy_targets({"path": str(near), "pageIndex": 0,
                                 "fontStrategy": "substitute-vera"})
    target = next(item for item in listing["targets"] if item["text"].strip() == "8,175.00")
    with pytest.raises(ValueError, match="overlap|covers"):
        edit_copy_preview({"path": str(near), "pageIndex": 0,
                           "fontStrategy": "substitute-vera", "targetId": target["id"],
                           "expectedSha256": listing["sha256"], "replacement": "8,275.00"})


# Replace-only group targets: adjacent plain runs on one line.

def _phrase_pdf(path: Path, *, rows=((60, 320), (210, 220)), font="Helvetica", size=14,
                first="Draft ", second="copy", second_font=None, second_dy=0.0,
                second_dx=0.0, control=True) -> None:
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    for x, y in rows:
        canvas.setFont(font, size)
        canvas.drawString(x, y, first)
        canvas.setFont(second_font or font, size)
        canvas.drawString(x + pdfmetrics.stringWidth(first, font, size) + second_dx,
                          y + second_dy, second)
    if control:
        canvas.showPage()
        canvas.setFont("Helvetica", 12)
        canvas.drawString(45, 260, "Untouched control page")
    canvas.save()


def _groups(listing: dict) -> list[dict]:
    return sorted((t for t in listing["targets"] if t.get("group")), key=lambda t: t["rect"][1])


def _singles(listing: dict) -> list[dict]:
    return [t for t in listing["targets"] if not t.get("group")]


def _page_stream(path: Path, index: int) -> bytes:
    with pikepdf.open(path) as pdf:
        contents = pdf.pages[index].obj.Contents
        streams = list(contents) if isinstance(contents, Array) else [contents]
        return b"".join(stream.read_bytes() for stream in streams)


def _group_request(source: Path, listing: dict, target: dict, replacement: str = "FINAL 42") -> dict:
    return {"path": str(source), "pageIndex": 0, "expectedSha256": listing["sha256"],
            "targetId": target["id"], "replacement": replacement}


def test_adjacent_helvetica_group_matches_reference_roundtrips_and_restores(tmp_path):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _phrase_pdf(source)
    original = source.read_bytes()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    # The four physical runs keep their raw text and stable ids; groups are extra.
    assert sorted(t["text"] for t in _singles(listing)) == ["Draft ", "Draft ", "copy", "copy"]
    assert listing["targetCount"] == 6 and not listing["capped"]
    again = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert [t["id"] for t in again["targets"]] == [t["id"] for t in listing["targets"]]
    upper, lower = _groups(listing)
    assert [g["text"] for g in (upper, lower)] == ["Draft copy", "Draft copy"]
    assert lower["replaceOnly"] is True and lower["memberCount"] == 2
    assert len({t["id"] for t in listing["targets"]}) == 6
    spec = _group_request(source, listing, lower)
    with pytest.raises(ValueError, match="replacement only"):
        edit_copy_preview({**{k: v for k, v in spec.items() if k != "replacement"},
                           "operation": "remove"})
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Draft copy" and preview["after"] == "FINAL 42"
    assert preview["group"] is True and preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source.pdf"]
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert source.read_bytes() == original
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})

    canvas = Canvas(str(reference), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 14)
    canvas.drawString(60, 320, "Draft ")
    canvas.drawString(60 + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), 320, "copy")
    canvas.drawString(210, 220, "FINAL 42")
    canvas.showPage()
    canvas.setFont("Helvetica", 12)
    canvas.drawString(45, 260, "Untouched control page")
    canvas.save()
    assert _pixels(output, 0) == _pixels(reference, 0)
    assert _pixels(output, 1) == _pixels(source, 1)
    assert _page_stream(output, 1) == _page_stream(source, 1)
    text = _words(output, 0)
    assert text.count("FINAL 42") == 1 and text.count("Draft copy") == 1
    with pdfium.PdfDocument(output) as document:
        page = document[0]
        textpage = page.get_textpage()
        new = [obj for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)
               if "FINAL 42" in _text_value(obj, textpage)]
        assert len(new) == 1
        matrix = new[0].get_matrix()
        assert new[0].get_font().get_base_name() == "Helvetica" and not new[0].get_font().is_embedded
        assert abs(new[0].get_font_size() - 14) < .01
        assert abs(matrix.e - 210) < .01 and abs(matrix.f - 220) < .01
        textpage.close()
    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Draft copy" and record["after"] == "FINAL 42"
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
    if shutil.which("pdftotext"):
        extracted = subprocess.check_output(["pdftotext", "-layout", str(output), "-"]).decode()
        assert extracted.count("FINAL 42") == 1 and extracted.count("Draft copy") == 1
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler_page_image(output, 0, tmp_path / "out0"),
                                     _poppler_page_image(reference, 0, tmp_path / "ref0")).getbbox() is None
        assert ImageChops.difference(_poppler_page_image(output, 1, tmp_path / "out1"),
                                     _poppler_page_image(source, 1, tmp_path / "src1")).getbbox() is None
    derived = edit_copy_targets({"path": str(output), "pageIndex": 0})
    assert any(t["text"].strip() == "FINAL 42" for t in _singles(derived))
    restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                       "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original


def _text_value(obj, textpage) -> str:
    from workpaper_engine.edit_copy import _text_of
    return _text_of(obj, textpage)


def test_cross_target_preview_is_bound_and_single_run_edits_still_work(tmp_path):
    source, output, single = (tmp_path / name for name in ("source.pdf", "group.pdf", "single.pdf"))
    _phrase_pdf(source)
    original = source.read_bytes()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    upper, lower = _groups(listing)
    spec = _group_request(source, listing, lower)
    preview = edit_copy_preview(spec)
    other = edit_copy_preview(_group_request(source, listing, upper))
    assert other["previewId"] != preview["previewId"]
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**_group_request(source, listing, upper), "previewId": preview["previewId"],
                         "output": str(output)})
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "FINAL 43", "previewId": preview["previewId"],
                         "output": str(output)})
    assert not output.exists()
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert source.read_bytes() == original and output.exists()
    # A single physical run is still replaced, with no group involved.
    copy_lower = max((t for t in _singles(listing) if t["text"] == "copy"), key=lambda t: t["rect"][1])
    single_spec = {**_group_request(source, listing, copy_lower, "memo")}
    single_preview = edit_copy_preview(single_spec)
    assert single_preview["before"] == "copy" and "group" not in single_preview
    edit_copy_apply({**single_spec, "previewId": single_preview["previewId"], "output": str(single)})
    assert _words(single, 0).count("memo") == 1 and _words(single, 0).count("copy") == 1
    removal = {**single_spec, "operation": "remove"}
    removal.pop("replacement")
    assert edit_copy_preview(removal)["after"] == ""
    assert source.read_bytes() == original


def test_group_text_is_exact_physical_text_and_never_inferred_from_ink_gaps(tmp_path):
    source = tmp_path / "courier.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("Courier", 12)
    canvas.drawString(80, 300, "I")
    canvas.drawString(80 + pdfmetrics.stringWidth("I", "Courier", 12), 300, "I")
    canvas.save()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert [t["text"] for t in _singles(listing)] == ["I", "I"]
    assert [g["text"] for g in _groups(listing)] == ["II"]
    if shutil.which("pdftotext"):
        extracted = subprocess.check_output(["pdftotext", str(source), "-"]).decode()
        assert "II" in extracted and "I I" not in extracted
    preview = edit_copy_preview(_group_request(source, listing, _groups(listing)[0], "OK"))
    assert preview["before"] == "II" and preview["after"] == "OK"


def test_word_space_runs_with_far_amount_keep_raw_singles_and_group_exact_text(tmp_path):
    source = tmp_path / "total.pdf"
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(60, 300, "Total")
    canvas.drawString(60 + pdfmetrics.stringWidth("Total ", "Helvetica", 12), 300, "receipts")
    canvas.drawString(360, 300, "1,000.00")
    canvas.save()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    raw_runs = {t["text"] for t in _singles(listing)}
    actual = {t["text"] for t in _singles(listing) if t["text"].strip() in ("Total", "receipts")}
    assert actual == {t for t in raw_runs if t.strip() in ("Total", "receipts")} and len(actual) == 2
    groups = _groups(listing)
    # Exactly the physical text, including any separator PDFium already supplied.
    assert [g["text"] for g in groups] == ["".join(sorted(actual, key=lambda v: v.strip() != "Total"))]
    assert groups[0]["text"].split() == ["Total", "receipts"]
    assert not any("1,000.00" in g["text"] for g in groups)
    preview = edit_copy_preview(_group_request(source, listing, groups[0], "Total paid"))
    assert preview["after"] == "Total paid"


@pytest.mark.parametrize("fixture", [
    {"second_font": "Courier"},
    {"second_dy": 1.5},
    {"second_dx": 19.0},
    # Half a word space, with and without a provided separator: any space would be a guess.
    {"second_dx": 1.95},
    {"first": "Draft", "second_dx": 1.95},
])
def test_mixed_font_baseline_gap_and_ambiguous_spacing_offer_no_group(tmp_path, fixture):
    source = tmp_path / "mixed.pdf"
    _phrase_pdf(source, control=False, **fixture)
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert _groups(listing) == [] and len(_singles(listing)) == 4


def test_neighbor_at_word_distance_or_longer_chain_offers_no_group(tmp_path):
    close, long_chain = tmp_path / "close.pdf", tmp_path / "long.pdf"
    canvas = Canvas(str(close), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 14)
    canvas.drawString(60, 300, "Draft ")
    canvas.drawString(60 + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), 300, "copy")
    canvas.setFont("Courier", 14)
    canvas.drawString(60 + pdfmetrics.stringWidth("Draft copy ", "Helvetica", 14), 300, "next")
    canvas.save()
    assert _groups(edit_copy_targets({"path": str(close), "pageIndex": 0})) == []
    canvas = Canvas(str(long_chain), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 12)
    x = 40
    for word in ("one ", "two ", "three ", "four ", "five"):
        canvas.drawString(x, 300, word)
        x += pdfmetrics.stringWidth(word, "Helvetica", 12)
    canvas.save()
    assert _groups(edit_copy_targets({"path": str(long_chain), "pageIndex": 0})) == []


def test_group_requires_plain_nonembedded_unrotated_unencoded_fonts(tmp_path):
    vera = tmp_path / "vera.pdf"
    pdfmetrics.registerFont(TTFont("LedgerGroupVera", str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    _phrase_pdf(vera, font="LedgerGroupVera", control=False)
    listing = edit_copy_targets({"path": str(vera), "pageIndex": 0})
    assert len(_singles(listing)) == 4 and _groups(listing) == []
    plain = tmp_path / "plain.pdf"
    _phrase_pdf(plain)
    assert len(_groups(edit_copy_targets({"path": str(plain), "pageIndex": 0}))) == 2
    encoded, rotated = tmp_path / "encoded.pdf", tmp_path / "rotated.pdf"
    with pikepdf.open(plain) as pdf:
        for font in pdf.pages[0].obj.Resources.Font.values():
            font.Encoding = Dictionary(Type=Name.Encoding, BaseEncoding=Name.WinAnsiEncoding,
                                       Differences=Array([1, Name.A]))
        pdf.save(encoded)
    with pikepdf.open(plain) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.save(rotated)
    for path in (encoded, rotated):
        listing = edit_copy_targets({"path": str(path), "pageIndex": 0})
        assert len(_singles(listing)) == 4 and _groups(listing) == []


def _two_t_pdf(path: Path, *, strip: bool) -> None:
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.setFillColorRGB(0, 0, 0)
    if strip:
        canvas.rect(98, 296, 17, 28, stroke=0, fill=1)  # Covers all ink of the first T only.
    canvas.setFont("Helvetica", 24)
    canvas.drawString(100, 300, "T")
    canvas.drawString(100 + pdfmetrics.stringWidth("T", "Helvetica", 24), 300, "T")
    canvas.save()


def test_every_group_member_must_paint_its_own_ink(tmp_path):
    hidden, visible, output = tmp_path / "hidden.pdf", tmp_path / "visible.pdf", tmp_path / "out.pdf"
    _two_t_pdf(hidden, strip=True)
    _two_t_pdf(visible, strip=False)
    original = hidden.read_bytes()
    listing = edit_copy_targets({"path": str(hidden), "pageIndex": 0})
    assert [g["text"] for g in _groups(listing)] == ["TT"]
    with pytest.raises(ValueError, match="not visibly printed"):
        edit_copy_preview(_group_request(hidden, listing, _groups(listing)[0], "XY"))
    with pytest.raises(ValueError, match="not visibly printed"):
        edit_copy_apply({**_group_request(hidden, listing, _groups(listing)[0], "XY"),
                         "previewId": "0" * 64, "output": str(output)})
    assert not output.exists() and hidden.read_bytes() == original
    listing = edit_copy_targets({"path": str(visible), "pageIndex": 0})
    request = _group_request(visible, listing, _groups(listing)[0], "XY")
    preview = edit_copy_preview(request)
    edit_copy_apply({**request, "previewId": preview["previewId"], "output": str(output)})
    assert _words(output, 0).count("XY") == 1


def test_group_keeps_drawing_under_other_members_and_refuses_later_cover(tmp_path):
    underlay, covered, output = (tmp_path / name for name in ("underlay.pdf", "covered.pdf", "out.pdf"))
    canvas = Canvas(str(underlay), pagesize=(500, 400), invariant=1)
    canvas.setFillColorRGB(.8, .9, 1)
    canvas.rect(40, 290, 200, 40, stroke=0, fill=1)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.setFont("Helvetica", 14)
    canvas.drawString(60, 300, "Draft ")
    canvas.drawString(60 + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), 300, "copy")
    canvas.save()
    listing = edit_copy_targets({"path": str(underlay), "pageIndex": 0})
    request = _group_request(underlay, listing, _groups(listing)[0], "FINAL 42")
    preview = edit_copy_preview(request)
    edit_copy_apply({**request, "previewId": preview["previewId"], "output": str(output)})
    with pdfium.PdfDocument(output) as edited, pdfium.PdfDocument(underlay) as original:
        after = edited[0].render(scale=2).to_pil().convert("RGB")
        before = original[0].render(scale=2).to_pil().convert("RGB")
    # Pixels of the drawing beside and under the members survive the edit.
    for point in ((90, 180), (400, 160), (130, 150), (130, 205)):
        assert after.getpixel(point) == before.getpixel(point) != (255, 255, 255)
    canvas = Canvas(str(covered), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 14)
    canvas.drawString(60, 300, "Draft ")
    canvas.drawString(60 + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), 300, "copy")
    canvas.setFillColorRGB(1, 1, 1)
    canvas.rect(55, 295, 80, 20, stroke=0, fill=1)
    canvas.save()
    listing = edit_copy_targets({"path": str(covered), "pageIndex": 0})
    with pytest.raises(ValueError, match="later drawing object"):
        edit_copy_preview(_group_request(covered, listing, _groups(listing)[0]))


def _on_black_pdf(path: Path, replacement: str | None = None, *, words: bool = True) -> None:
    canvas = Canvas(str(path), pagesize=(300, 150), invariant=1)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.rect(39, 57, 6, 20, stroke=0, fill=1)
    canvas.setFont("Helvetica", 14)
    if words:
        canvas.drawString(40, 60, "Draft ")
        canvas.drawString(40 + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), 60, "copy")
    elif replacement:
        canvas.drawString(40, 60, replacement)
    canvas.save()


def test_group_replacement_must_leave_its_own_visible_ink(tmp_path):
    source, output, ghost, bare = (tmp_path / name for name in
                                   ("on_black.pdf", "out.pdf", "ghost.pdf", "bare.pdf"))
    _on_black_pdf(source)
    _on_black_pdf(ghost, "I", words=False)
    _on_black_pdf(bare, words=False)
    # Independent references: an "I" entirely on black looks exactly like no glyph.
    assert _pixels(ghost, 0) == _pixels(bare, 0)
    original = source.read_bytes()
    listing = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert [g["text"] for g in _groups(listing)] == ["Draft copy"]
    hidden = _group_request(source, listing, _groups(listing)[0], "I")
    with pytest.raises(ValueError, match="replacement text is not visibly printed"):
        edit_copy_preview(hidden)
    with pytest.raises(ValueError, match="replacement text is not visibly printed"):
        edit_copy_apply({**hidden, "previewId": "0" * 64, "output": str(output)})
    assert not output.exists() and source.read_bytes() == original
    request = _group_request(source, listing, _groups(listing)[0], "OK")
    preview = edit_copy_preview(request)
    edit_copy_apply({**request, "previewId": preview["previewId"], "output": str(output)})
    assert _words(output, 0).count("OK") == 1 and source.read_bytes() == original


def _rows_pdf(path: Path, rows, extra=None) -> bytes:
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.setFont("Helvetica", 14)
    for x, y in rows:
        canvas.drawString(x, y, "Draft ")
        canvas.drawString(x + pdfmetrics.stringWidth("Draft ", "Helvetica", 14), y, "copy")
    if extra:
        canvas.drawString(*extra)
    canvas.save()
    return path.read_bytes()


def test_group_text_position_verifier_refuses_moved_duplicate_with_same_multiset(tmp_path):
    from collections import Counter
    from workpaper_engine.edit_copy import _final_text_objects, _verify_group_text_positions
    source = _rows_pdf(tmp_path / "source.pdf", [(60, 320), (60, 260), (60, 200)])
    kept = _rows_pdf(tmp_path / "kept.pdf", [(60, 320), (60, 260)], (60, 200, "FINAL 42"))
    moved = _rows_pdf(tmp_path / "moved.pdf", [(60, 320), (90, 260)], (60, 200, "FINAL 42"))
    objects = _final_text_objects(source, 0)
    assert [value for value, _ in objects] == ["Draft", "copy"] * 3
    members = [(4, "Draft ", objects[4][1]), (5, "copy", objects[5][1])]
    after_rect = next(rect for value, rect in _final_text_objects(kept, 0) if value == "FINAL 42")
    _verify_group_text_positions(source, kept, 0, members, "FINAL 42", after_rect)
    assert (Counter(value for value, _ in _final_text_objects(kept, 0)) ==
            Counter(value for value, _ in _final_text_objects(moved, 0)))
    with pytest.raises(ValueError, match="moved or changed another printed text"):
        _verify_group_text_positions(source, moved, 0, members, "FINAL 42", after_rect)
    with pytest.raises(ValueError, match="Cannot identify the selected printed runs"):
        _verify_group_text_positions(source, kept, 0, [(3, "Draft ", objects[4][1]), members[1]],
                                     "FINAL 42", after_rect)


def test_one_item_pages_reach_every_group_with_small_physical_cap(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    source = tmp_path / "split.pdf"
    _phrase_pdf(source, control=False)
    monkeypatch.setattr(edit_copy, "MAX_PAGE_TEXT_OBJECTS", 4)
    ids, offset, offsets = [], 0, []
    while True:
        page = edit_copy_targets({"path": str(source), "pageIndex": 0,
                                  "targetLimit": 1, "targetOffset": offset})
        assert len(page["targets"]) == 1 and page["targetCount"] == 6
        ids.append(page["targets"][0]["id"])
        if not page["capped"]:
            assert "nextOffset" not in page
            break
        assert page["nextOffset"] == offset + 1 <= 5
        offset = page["nextOffset"]
        offsets.append(offset)
    assert len(ids) == 6 == len(set(ids)) and offsets == [1, 2, 3, 4, 5]
    window = edit_copy_targets({"path": str(source), "pageIndex": 0, "targetLimit": 2, "targetOffset": 5})
    assert len(window["targets"]) == 1 and not window["capped"]
    with pytest.raises(ValueError, match="window"):
        edit_copy_targets({"path": str(source), "pageIndex": 0, "targetOffset": 7})


# Opt-in two-run whole-line choice for one embedded regular LiberationSans subset.

SPLIT_ROWS = ((48, 152), (72, 72))
SUBSTITUTE = "substitute-vera"


def _register_split_fonts() -> None:
    liberation = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    if not liberation.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerSplitLiberation", str(liberation)))
    pdfmetrics.registerFont(TTFont("LedgerSplitVera", str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))


def _split_page(canvas, font, rows=SPLIT_ROWS, *, first="Draft ", second="copy", second_font=None,
                second_dx=0.0, second_dy=0.0, second_size=None, third_gap=None,
                before=None, after=None) -> None:
    """Rows of drawString(first) then an adjacent drawString(second) at the source font's own advance."""
    if before is not None:
        before(canvas)
    for x, y in rows:
        canvas.setFont(font, 14)
        canvas.drawString(x, y, first)
        start = x + pdfmetrics.stringWidth(first, font, 14) + second_dx
        canvas.setFont(second_font or font, second_size or 14)
        canvas.drawString(start, y + second_dy, second)
        if third_gap is not None:
            end = start + pdfmetrics.stringWidth(second, second_font or font, second_size or 14)
            canvas.setFont(font, 14)
            canvas.drawString(end + third_gap, y, "!")
    if after is not None:
        after(canvas)


def _split_two_page(path: Path) -> None:
    _register_split_fonts()
    canvas = Canvas(str(path), pagesize=(320, 220), invariant=1)
    _split_page(canvas, "Helvetica")
    canvas.showPage()
    _split_page(canvas, "LedgerSplitLiberation")
    canvas.save()


def _split_one_page(path: Path, rows=SPLIT_ROWS, font="LedgerSplitLiberation", **kwargs) -> None:
    _register_split_fonts()
    canvas = Canvas(str(path), pagesize=(320, 220), invariant=1)
    _split_page(canvas, font, rows, **kwargs)
    canvas.save()


def _substituted(path: Path, index: int, **extra) -> dict:
    return edit_copy_targets({"path": str(path), "pageIndex": index, "fontStrategy": SUBSTITUTE, **extra})


def _split_request(path: Path, listing: dict, target: dict, replacement: str = "Final page",
                   index: int = 1) -> dict:
    return {"path": str(path), "pageIndex": index, "expectedSha256": listing["sha256"],
            "targetId": target["id"], "replacement": replacement, "fontStrategy": SUBSTITUTE}


def _fill(obj) -> tuple[int, ...]:
    color = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
    assert raw.FPDFPageObj_GetFillColor(obj, *[ctypes.byref(c) for c in color])
    return tuple(c.value for c in color)


def _page_text_objects(path, index: int) -> list[dict]:
    from workpaper_engine import edit_copy
    found = []
    with pdfium.PdfDocument(path) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1):
                matrix = obj.get_matrix()
                font = obj.get_font()
                found.append({"text": " ".join(_text_value(obj, textpage).split()),
                              "digest": edit_copy._pdfium_font_digest(font, {}),
                              "embedded": bool(font.is_embedded), "size": obj.get_font_size(),
                              "e": matrix.e, "f": matrix.f, "color": _fill(obj)})
        finally:
            textpage.close()
    return found


def _outside_is_identical(before: Image.Image, after: Image.Image, rect: list[float]) -> None:
    assert before.size == after.size
    assert ImageChops.difference(before, after).getbbox() is not None
    box = (max(0, int(rect[0] * before.width) - 12), max(0, int(rect[1] * before.height) - 12),
           min(before.width, int(rect[2] * before.width) + 60),
           min(before.height, int(rect[3] * before.height) + 12))
    before, after = before.copy(), after.copy()
    before.paste((255, 255, 255), box)
    after.paste((255, 255, 255), box)
    assert ImageChops.difference(before, after).getbbox() is None


def test_split_liberation_lines_are_offered_only_after_opt_in_and_keep_listing_contracts(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    source = tmp_path / "source.pdf"
    _split_two_page(source)
    # Ordinary listing: the embedded page offers nothing; the Helvetica page keeps its standard groups.
    plain = edit_copy_targets({"path": str(source), "pageIndex": 1})
    assert plain["targets"] == [] and plain["targetCount"] == 0
    standard = edit_copy_targets({"path": str(source), "pageIndex": 0})
    assert [g["text"] for g in _groups(standard)] == ["Draft copy", "Draft copy"]
    assert standard["targetCount"] == 6
    # Opt-in does not turn standard singles into groups on the Helvetica page.
    helvetica = _substituted(source, 0)
    assert _groups(helvetica) == [] and helvetica["targetCount"] == 4
    assert not any("fontStrategy" in t for t in helvetica["targets"])

    listing = _substituted(source, 1)
    singles = _singles(listing)
    assert sorted(t["text"] for t in singles) == ["Draft ", "Draft ", "copy", "copy"]
    assert listing["targetCount"] == 6 and not listing["capped"]
    assert [bool(t.get("group")) for t in listing["targets"]] == [False] * 4 + [True] * 2
    upper, lower = _groups(listing)
    assert [g["text"] for g in (upper, lower)] == ["Draft copy", "Draft copy"]
    assert upper["id"] != lower["id"] and len({t["id"] for t in listing["targets"]}) == 6
    assert lower["rect"][1] > upper["rect"][1]
    for line in (upper, lower):
        assert line["replaceOnly"] is True and line["memberCount"] == 2
        assert "".join(line["memberTexts"]) == "Draft copy"
        assert line["fontStrategy"] == SUBSTITUTE and line["replacementFont"] == "Bitstream Vera Sans"
        assert line["sourceFont"].endswith("+LiberationSans")
        assert line["sourceFont"] == singles[0]["sourceFont"]
    again = _substituted(source, 1)
    assert [t["id"] for t in again["targets"]] == [t["id"] for t in listing["targets"]]

    # Adding the whole-line choices leaves every single run's id, text and place unchanged.
    monkeypatch.setattr(edit_copy, "_subset_group_targets", lambda *args, **kwargs: [])
    without_groups = _substituted(source, 1)
    monkeypatch.undo()
    assert without_groups["targets"] == singles

    # Every entry is reachable one at a time, groups last.
    ids, offset = [], 0
    while True:
        page = _substituted(source, 1, targetLimit=1, targetOffset=offset)
        assert len(page["targets"]) == 1 and page["targetCount"] == 6
        ids.append(page["targets"][0]["id"])
        if not page["capped"]:
            break
        offset = page["nextOffset"]
    assert ids == [t["id"] for t in listing["targets"]]


def test_split_liberation_lower_line_replaces_with_exact_font_geometry_and_restore(tmp_path):
    from workpaper_engine import edit_copy
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    _split_two_page(source)
    original = source.read_bytes()
    listing = _substituted(source, 1)
    upper, lower = _groups(listing)
    spec = _split_request(source, listing, lower)

    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({k: v for k, v in spec.items() if k != "fontStrategy"})
    with pytest.raises(ValueError, match="only for replacement"):
        edit_copy_preview({**{k: v for k, v in spec.items() if k != "replacement"}, "operation": "remove"})
    with pytest.raises(ValueError, match="strategy"):
        edit_copy_preview({**spec, "fontStrategy": "auto"})

    preview = edit_copy_preview(spec)
    assert preview["before"] == "Draft copy" and preview["after"] == "Final page"
    assert preview["group"] is True and preview["memberCount"] == 2
    for key in ("fontStrategy", "sourceFont", "replacementFont"):
        assert preview[key] == lower[key]
    assert preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source.pdf"]

    # Tokens bind the occurrence, the replacement text and the one chosen strategy.
    other = edit_copy_preview(_split_request(source, listing, upper))
    assert other["previewId"] != preview["previewId"]
    for wrong in ({"targetId": upper["id"]}, {"replacement": "Final plan"}):
        with pytest.raises(ValueError, match="preview changed"):
            edit_copy_apply({**spec, **wrong, "previewId": preview["previewId"],
                             "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"] and applied["group"] is True
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})

    # Page one is untouched, byte for byte in its drawing and pixel for pixel.
    assert _pixels(output, 0) == _pixels(source, 0)
    assert _page_stream(output, 0) == _page_stream(source, 0)
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 2

    # Extracts by position: the upper line stays where it was, the lower line is one new run.
    before_objects = edit_copy._final_text_objects(original, 1)
    after_objects = edit_copy._final_text_objects(output.read_bytes(), 1)
    upper_before = [item for item in before_objects if item[1][1] < .5]
    upper_after = [item for item in after_objects if item[1][1] < .5]
    assert len(upper_before) == 2 and len(upper_after) == 2
    for (old_text, old_rect), (new_text, new_rect) in zip(upper_before, upper_after):
        assert old_text == new_text and max(abs(a - b) for a, b in zip(old_rect, new_rect)) <= .0001
    lower_after = [item for item in after_objects if item[1][1] >= .5]
    assert [text for text, _ in lower_after] == ["Final page"]
    new_rect = lower_after[0][1]
    words = _words(output, 1)
    assert words.count("Final page") == 1 and words.count("Draft copy") == 1
    assert _words(source, 1).count("Draft copy") == 2

    # Pixels outside the mutated line are the source's, including the whole upper line.
    with pdfium.PdfDocument(source) as before_pdf, pdfium.PdfDocument(output) as after_pdf:
        before_image = before_pdf[1].render(scale=2).to_pil().convert("RGB")
        after_image = after_pdf[1].render(scale=2).to_pil().convert("RGB")
    _outside_is_identical(before_image, after_image, lower["rect"])

    # The source resource's own program stays bound to the upper line; the new run is exact Vera.
    with pikepdf.open(source) as pdf:
        programs = [sha256(font.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                    for font in pdf.pages[1].obj.Resources.Font.values()
                    if "LiberationSans" in str(font.get(Name("/BaseFont"), ""))]
    assert len(programs) == 1
    vera = sha256((Path(reportlab.__file__).parent / "fonts" / "Vera.ttf").read_bytes()).hexdigest()
    src_objects = _page_text_objects(source, 1)
    out_objects = _page_text_objects(output, 1)
    assert len(src_objects) == 4 and len(out_objects) == 3
    assert {o["digest"] for o in src_objects} == {programs[0]}
    kept = sorted((o for o in out_objects if o["text"] != "Final page"), key=lambda o: o["e"])
    expected_kept = sorted((o for o in src_objects if o["f"] > 100), key=lambda o: o["e"])
    assert len(kept) == 2
    for now, then in zip(kept, expected_kept):
        assert now["digest"] == programs[0] and now["embedded"] and now["text"] == then["text"]
        assert abs(now["e"] - then["e"]) < .01 and abs(now["f"] - then["f"]) < .01
        assert abs(now["size"] - then["size"]) < .01 and now["color"] == then["color"]
    lower_source = sorted((o for o in src_objects if o["f"] < 100), key=lambda o: o["e"])
    new = [o for o in out_objects if o["text"] == "Final page"]
    assert len(new) == 1 and new[0]["embedded"] and new[0]["digest"] == vera
    assert abs(new[0]["size"] - 14) < .01 and abs(new[0]["e"] - 72) < .01 and abs(new[0]["f"] - 72) < .01
    assert new[0]["color"] == lower_source[0]["color"] == lower_source[1]["color"]
    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Draft copy" and record["after"] == "Final page"
        assert record["targetId"] == lower["id"] and record["pageIndex"] == 1
        assert record["parentSha256"] == listing["sha256"] and record["actor"] == "agent"
        descendants = [sha256(desc.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                       for font in pdf.pages[1].obj.Resources.Font.values()
                       for desc in font.get(Name("/DescendantFonts"), [])
                       if Name("/FontFile2") in desc.FontDescriptor]
        assert vera in descendants

    # The adapted group verifier proves the bundled program, size, origin and color; it also
    # still refuses an embedded replacement on the standard (original font) path.
    final = output.read_bytes()
    expected = {"font": "BitstreamVeraSans-Roman", "size": 14, "origin": (72, 72),
                "color": lower_source[0]["color"]}
    edit_copy._verify_group_output(final, 1, "Final page", new_rect, expected, vera)
    for wrong in ({}, {"origin": (73, 72)}, {"size": 13}, {"color": (255, 0, 0, 255)}):
        with pytest.raises(ValueError, match="bundled Vera"):
            edit_copy._verify_group_output(final, 1, "Final page", new_rect, {**expected, **wrong},
                                           "0" * 64 if not wrong else vera)
    with pytest.raises(ValueError, match="keep the original font"):
        edit_copy._verify_group_output(final, 1, "Final page", new_rect, expected)

    derived = edit_copy_targets({"path": str(output), "pageIndex": 1})
    assert any(t["text"].strip() == "Final page" for t in derived["targets"])
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]
    if shutil.which("pdftotext"):
        extracted = subprocess.check_output(["pdftotext", "-f", "2", "-l", "2", "-layout",
                                             str(output), "-"]).decode()
        assert extracted.count("Final page") == 1 and extracted.count("Draft copy") == 1
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler_page_image(output, 0, tmp_path / "out0"),
                                     _poppler_page_image(source, 0, tmp_path / "src0")).getbbox() is None
        _outside_is_identical(_poppler_page_image(source, 1, tmp_path / "src1"),
                              _poppler_page_image(output, 1, tmp_path / "out1"), lower["rect"])


def test_split_liberation_refuses_stale_mismatched_and_clobbering_requests(tmp_path, monkeypatch):
    from workpaper_engine import edit_copy
    source = tmp_path / "source.pdf"
    _split_two_page(source)
    listing = _substituted(source, 1)
    lower = _groups(listing)[1]
    spec = _split_request(source, listing, lower)
    with pytest.raises(ValueError, match="Open this source revision"):
        edit_copy_preview({k: v for k, v in spec.items() if k != "expectedSha256"})
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview({**spec, "expectedSha256": "0" * 64})
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**spec, "targetId": "0" * 32})
    # A standard group id from the Helvetica page is not an option on the embedded page.
    standard = _groups(edit_copy_targets({"path": str(source), "pageIndex": 0}))[1]
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**spec, "targetId": standard["id"]})
    preview = edit_copy_preview(spec)

    existing = tmp_path / "existing.pdf"
    existing.write_bytes(b"keep me")
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(existing)})
    assert existing.read_bytes() == b"keep me"

    def changed(*_):
        raise ValueError("The source changed while applying. Preview again.")

    monkeypatch.setattr(edit_copy, "require_current_snapshot", changed)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(tmp_path / "late.pdf")})
    monkeypatch.undo()
    assert not (tmp_path / "late.pdf").exists()

    # A font program PDFium cannot tie to the resource offers neither singles nor lines.
    monkeypatch.setattr(edit_copy, "_pdfium_font_digest", lambda font, cache: "0" * 64)
    assert _substituted(source, 1)["targets"] == []
    monkeypatch.undo()
    # Advances that cannot be validated offer the singles, never a guessed line.
    for widths in (None, {char: 1000.0 for char in "Draft copy"}):
        monkeypatch.setattr(edit_copy, "_subset_char_widths", lambda data, index, full, widths=widths: widths)
        stale = _substituted(source, 1)
        monkeypatch.undo()
        assert _groups(stale) == [] and len(_singles(stale)) == 4

    # The source file changing after listing is refused before anything is read.
    _split_one_page(source, rows=((20, 100),))
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(spec)


def test_split_liberation_group_uses_the_resource_own_widths_and_fails_closed(tmp_path):
    from workpaper_engine import edit_copy
    source, tampered = tmp_path / "source.pdf", tmp_path / "tampered.pdf"
    _split_one_page(source, rows=((48, 152),))
    group = _groups(_substituted(source, 0))
    assert len(group) == 1
    widths = edit_copy._subset_char_widths(source.read_bytes(), 0, group[0]["sourceFont"])
    assert widths is not None
    for char in "Draft copy":
        assert abs(widths[char] - pdfmetrics.stringWidth(char, "LedgerSplitLiberation", 1000)) < .6
    # The replacement font is a different face and is never what advances are read from.
    assert any(abs(widths[char] - pdfmetrics.stringWidth(char, "LedgerSplitVera", 1000)) > 5
               for char in "Draft copy")
    # Doubling the PDF's own advances makes the placed runs no longer adjacent.
    with pikepdf.open(source) as pdf:
        font = next(font for font in pdf.pages[0].obj.Resources.Font.values()
                    if "LiberationSans" in str(font.get(Name("/BaseFont"), "")))
        font.Widths = Array([int(width) * 2 for width in font.Widths])
        pdf.save(tampered)
    assert _groups(_substituted(tampered, 0)) == []


def test_to_unicode_parser_fails_closed():
    from workpaper_engine import edit_copy
    good = ("1 begincodespacerange\n<00> <FF>\nendcodespacerange\n2 beginbfchar\n"
            "<01> <0044>\n<20> <0020>\nendbfchar\n")
    assert edit_copy._simple_to_unicode(good) == {1: "D", 0x20: " "}
    # Genuine comments, anywhere outside a literal string, are ignored.
    commented = ("%!PS-Adobe-3.0 Resource-CMap\n% beginbfrange begincidrange /Base usecmap\n" +
                 good.replace("2 beginbfchar", "2 beginbfchar % beginbfchar usecmap").replace(
                     "<01> <0044>\n", "<01> <0044>\n% endbfchar <02> <0045>\n"))
    assert edit_copy._simple_to_unicode(commented) == {1: "D", 0x20: " "}
    assert edit_copy._simple_to_unicode("/Registry (Ado%be) def\n" + good) == {1: "D", 0x20: " "}
    for bad in ("", good.replace("2 beginbfchar", "3 beginbfchar"),
                "/Base usecmap\n" + good,                       # inherited map
                good + "/UseCMap /Base def\n",
                good + "1 begincidchar\n<01> 1\nendcidchar\n",  # unsupported mapping operators
                good + "1 beginnotdefrange\n<00> <1F> 1\nendnotdefrange\n",
                good + "1 beginnotdefchar\n<00> 1\nendnotdefchar\n",
                good + "1 begincidrange\n<00> <01> 1\nendcidrange\n",
                "/Registry (Adobe\n" + good,                    # unbalanced literal string
                good + " " * edit_copy.MAX_TO_UNICODE_BYTES,    # decoded size cap
                good.replace("<01> <0044>\n", "<01> <0044>\n% a comment\n<02> <0046>\n"),  # pair count still checked
                good.replace("<20> <0020>", "<01> <0020>"),
                good + "1 beginbfrange\n<00> <01> <0041>\nendbfrange\n",
                good.replace("1 begincodespacerange", "2 begincodespacerange"),
                good.replace("<00> <FF>", "<00> <FF>\nendcodespacerange\n1 begincodespacerange\n<00> <01>")):
        assert edit_copy._simple_to_unicode(bad) is None


@pytest.mark.parametrize("fixture", [
    {"second_dx": 19.0},                              # column gap
    {"second_dx": 1.95},                              # half a word space
    {"second_dx": -6.0},                              # overlapping runs
    {"second_dy": 1.5},                               # different baseline
    {"second_size": 13.0},                            # different point size
    {"second_font": "Helvetica"},                     # unsupported neighbor font
    {"second_font": "Courier"},
    {"second_font": "LedgerSplitVera"},               # different embedded program
    {"first": "Draft", "second_dx": 1.95},            # half a space, nothing typed: never guessed
    {"third_gap": 0.0},                               # a third adjacent run is never half-selected
    {"third_gap": 6.0},                               # a third run closer than one point size
])
def test_split_liberation_runs_without_proof_offer_no_line(tmp_path, fixture):
    source = tmp_path / "unproven.pdf"
    _split_one_page(source, rows=((48, 152),), **fixture)
    assert _groups(_substituted(source, 0)) == []


def test_far_third_run_leaves_the_pair_selectable_and_neighbor_untouched(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "edited.pdf"
    _split_one_page(source, rows=((48, 152),), third_gap=60.0)
    listing = _substituted(source, 0)
    groups = _groups(listing)
    # Physical runs are "Draft " and "copy"; the generated unowned space PDFium places
    # before the distant "!" is never part of the line, its members or its tokens.
    assert [g["text"] for g in groups] == ["Draft copy"] and groups[0]["memberCount"] == 2
    assert groups[0]["memberTexts"] == ["Draft ", "copy"]
    assert len(_singles(listing)) == 3
    spec = _split_request(source, listing, groups[0], "Final page", 0)
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Draft copy" and preview["previewId"] == edit_copy_preview(spec)["previewId"]
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert applied["before"] == "Draft copy" and applied["previewId"] == preview["previewId"]
    with pikepdf.open(output) as pdf:
        assert read_edit_provenance(pdf)["before"] == "Draft copy"
    words = _words(output, 0)
    assert words.count("Final page") == 1 and words.count("!") == 1 and words.count("Draft") == 0
    # The far neighbor is the same object at the same place, with the same program, and pixels.
    before = [o for o in _page_text_objects(source, 0) if o["text"] == "!"]
    after = [o for o in _page_text_objects(output, 0) if o["text"] == "!"]
    assert len(before) == len(after) == 1
    assert before[0]["digest"] == after[0]["digest"] and after[0]["embedded"]
    assert all(abs(before[0][k] - after[0][k]) < .01 for k in ("e", "f", "size"))
    assert before[0]["color"] == after[0]["color"]
    with pdfium.PdfDocument(source) as before_pdf, pdfium.PdfDocument(output) as after_pdf:
        _outside_is_identical(before_pdf[0].render(scale=2).to_pil().convert("RGB"),
                              after_pdf[0].render(scale=2).to_pil().convert("RGB"), groups[0]["rect"])


class _TextPage:
    def __init__(self, text: str) -> None:
        self.text = text

    def get_text_range(self, index: int, count: int) -> str:
        return self.text[index:index + count]


def test_group_member_ends_at_its_final_owned_character_and_fails_closed():
    from workpaper_engine import edit_copy
    page = _TextPage("Draft copy !")                       # indexes: copy 6-9, 10 is the gap, "!" is 11
    member = {"ptr": 1, "value": "copy "}

    def trimmed(owned, spaces, value="copy "):
        found = edit_copy._through_final_owned(page, {**member, "value": value}, {1: owned}, spaces)
        return None if found is None else found["value"]

    assert trimmed([6, 7, 8, 9], {10}) == "copy"             # generated, unowned suffix only
    assert trimmed([6, 7, 8, 9, 10], set()) == "copy "       # an owned trailing space is kept
    assert trimmed([6, 7, 8, 9, 10], {10}) == "copy "        # owned wins over a generated look-alike
    assert trimmed([6, 7, 8, 9], {10}, "copy") == "copy"
    assert edit_copy._through_final_owned(_TextPage("Draft co y !"), {**member, "value": "co y "},
                                          {1: [6, 7, 9]}, {8, 10})["value"] == "co y"   # verified separator inside
    assert trimmed([6, 7, 8, 9], set()) is None              # suffix not shown to be generated
    assert trimmed([6, 7, 9], set(), "copy") is None         # unowned gap that is not a generated space
    assert trimmed([6, 7, 8, 9], {10}, "copy!") is None      # suffix is not a space
    assert trimmed([6, 7, 8, 9], {10}, "cxpy ") is None      # owned text disagrees with the run's value
    assert trimmed([], {10}) is None and trimmed([9, 8, 7, 6], {10}) is None
    assert trimmed([10], {9}, " ") is None                   # nothing printed


def _fonts_used_by_each_run(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        page, current, used = pdf.pages[0], None, []
        for operands, operator in pikepdf.parse_content_stream(page):
            if str(operator) == "Tf":
                current = str(operands[0])
            elif str(operator) in ("Tj", "TJ"):
                used.append(current)
        return used


def _liberation_resources(path: Path) -> dict[str, tuple[int, int]]:
    with pikepdf.open(path) as pdf:
        return {name: font.objgen for name, font in pdf.pages[0].obj.Resources.Font.items()
                if "LiberationSans" in str(font.get(Name("/BaseFont"), ""))}


def _second_run_resource(source: Path, output: Path, *, twin: bool) -> None:
    """Point the line's second text use at its own copy of the font dictionary, or at the first's."""
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0]
        fonts = page.obj.Resources.Font
        first = next(name for name, font in fonts.items() if "LiberationSans" in str(font.get(Name("/BaseFont"), "")))
        key = "/LiberationSecondRun" if twin else first
        if twin:
            fonts[key] = pdf.make_indirect(Dictionary({name: value for name, value in fonts[first].items()}))
        rewritten, size, shows = [], None, 0
        for operands, operator in pikepdf.parse_content_stream(page):
            if str(operator) == "Tf":
                size = operands[1]
            if str(operator) in ("Tj", "TJ"):
                shows += 1
                if shows == 2:
                    make = getattr(pikepdf, "ContentStreamInstruction", lambda *pair: tuple(pair))
                    rewritten.append(make([Name(key), size], pikepdf.Operator("Tf")))
            rewritten.append((operands, operator))
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(rewritten))
        pdf.save(output)


def test_two_distinct_font_resources_for_the_runs_offer_no_line(tmp_path):
    base, same, twin = (tmp_path / name for name in ("base.pdf", "same.pdf", "twin.pdf"))
    _split_one_page(base, rows=((48, 152),))
    # ReportLab aliases equal font names to one resource, so this is the ordinary success.
    assert len(_liberation_resources(base)) == 1
    assert [g["text"] for g in _groups(_substituted(base, 0))] == ["Draft copy"]

    # Control: the same rewrite of the second text use, still on the one resource, keeps the line.
    _second_run_resource(base, same, twin=False)
    resources = _liberation_resources(same)
    assert len(resources) == 1 and set(_fonts_used_by_each_run(same)) == set(resources)
    assert [g["text"] for g in _groups(_substituted(same, 0))] == ["Draft copy"]

    # The fixture itself uses two resources: two font dictionaries, each drawing one run.
    _second_run_resource(base, twin, twin=True)
    resources = _liberation_resources(twin)
    used = _fonts_used_by_each_run(twin)
    assert len(resources) == 2 and len({objgen for objgen in resources.values()}) == 2
    assert all(objgen[0] > 0 for objgen in resources.values())
    assert len(used) == 2 and used[0] != used[1] and set(used) == set(resources)
    assert _groups(_substituted(twin, 0)) == []


def _without_name_table(source: Path, output: Path) -> None:
    with pikepdf.open(source) as pdf:
        targets = [font for font in pdf.pages[0].obj.Resources.Font.values()
                   if "LiberationSans" in str(font.get(Name("/BaseFont"), "")) and
                   Name("/FontDescriptor") in font and Name("/FontFile2") in font.FontDescriptor]
        assert len(targets) == 1
        stream = targets[0].FontDescriptor.FontFile2
        program = bytearray(stream.read_bytes())
        for index in range(struct.unpack_from(">H", program, 4)[0]):
            at = 12 + 16 * index
            if bytes(program[at:at + 4]) == b"name":
                program[at:at + 4] = b"nam_"
        stream.write(bytes(program))
        stream.Length1 = len(program)
        pdf.save(output)


def test_group_needs_the_programs_own_liberation_name_but_singles_keep_generic_support(tmp_path):
    from workpaper_engine import edit_copy
    base, anonymous = tmp_path / "base.pdf", tmp_path / "anonymous.pdf"
    _split_one_page(base, rows=((48, 152),))
    assert edit_copy._substitution_fonts(base.read_bytes(), 0)["LiberationSans"][3] == "LiberationSans"
    assert len(_groups(_substituted(base, 0))) == 1

    _without_name_table(base, anonymous)
    admitted = edit_copy._substitution_fonts(anonymous.read_bytes(), 0)
    assert admitted["LiberationSans"][2] == "regular" and admitted["LiberationSans"][3] is None
    listing = _substituted(anonymous, 0)
    assert len(_singles(listing)) == 2 and _groups(listing) == []


def test_to_unicode_stream_dictionary_inheritance_refuses_the_group(tmp_path):
    base, inherited = tmp_path / "base.pdf", tmp_path / "inherited.pdf"
    _split_one_page(base, rows=((48, 152),))
    assert len(_groups(_substituted(base, 0))) == 1
    with pikepdf.open(base) as pdf:
        targets = [font for font in pdf.pages[0].obj.Resources.Font.values()
                   if "LiberationSans" in str(font.get(Name("/BaseFont"), "")) and
                   isinstance(font.get(Name("/ToUnicode")), pikepdf.Stream)]
        assert len(targets) == 1
        targets[0].ToUnicode.UseCMap = Name("/Identity-H")
        pdf.save(inherited)
    with pikepdf.open(inherited) as pdf:
        assert any(Name("/UseCMap") in font.ToUnicode for font in pdf.pages[0].obj.Resources.Font.values()
                   if Name("/ToUnicode") in font)
    listing = _substituted(inherited, 0)
    assert len(_singles(listing)) == 2 and _groups(listing) == []


def _fake_stream(entries: dict, payload: bytes):
    class Stream:
        reads = 0

        def get(self, key, default=None):
            return entries.get(str(key), default)

        def __contains__(self, key):
            return str(key) in entries

        def read_raw_bytes(self):
            Stream.reads += 1
            return payload
    return Stream


def test_encoded_to_unicode_bytes_are_bounded_before_any_raw_read():
    from workpaper_engine import edit_copy
    limit = edit_copy.MAX_TO_UNICODE_BYTES
    assert limit <= 16_384
    stream = _fake_stream({"/Length": 128 * 1024 * 1024}, b"tiny")
    assert edit_copy._bounded_stream_bytes(stream(), limit) is None and stream.reads == 0
    for length in (limit + 1, 0, -1):
        stream = _fake_stream({"/Length": length}, b"tiny")
        assert edit_copy._bounded_stream_bytes(stream(), limit) is None and stream.reads == 0
    stream = _fake_stream({}, b"tiny")                         # undeclared length is never trusted
    assert edit_copy._bounded_stream_bytes(stream(), limit) is None and stream.reads == 0
    stream = _fake_stream({"/Length": 4, "/Filter": Name("/LZWDecode")}, b"tiny")
    assert edit_copy._bounded_stream_bytes(stream(), limit) is None and stream.reads == 0
    stream = _fake_stream({"/Length": 3}, b"tiny")             # read size must equal the declared size
    assert edit_copy._bounded_stream_bytes(stream(), limit) is None and stream.reads == 1
    stream = _fake_stream({"/Length": 4}, b"tiny")
    assert edit_copy._bounded_stream_bytes(stream(), limit) == b"tiny" and stream.reads == 1


def test_real_to_unicode_streams_are_bounded_when_encoded_and_decoded():
    from workpaper_engine import edit_copy
    limit = edit_copy.MAX_TO_UNICODE_BYTES

    def saved(payload: bytes, flate: bool) -> pikepdf.Pdf:
        pdf = pikepdf.new()
        stream = pikepdf.Stream(pdf, payload)
        if flate:
            stream.write(zlib.compress(payload), filter=Name.FlateDecode)
        pdf.Root.Probe = stream
        buffer = BytesIO()
        pdf.save(buffer)
        return pikepdf.open(BytesIO(buffer.getvalue()))

    small = b"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
    for flate in (False, True):
        with saved(small, flate) as pdf:
            assert edit_copy._bounded_stream_bytes(pdf.Root.Probe, limit) == small
    with saved(b"a" * (limit + 1), False) as pdf:
        assert edit_copy._bounded_stream_bytes(pdf.Root.Probe, limit) is None
    with saved(b"a" * (limit + 1), True) as pdf:            # tiny when encoded, too big when decoded
        assert int(pdf.Root.Probe.get(Name("/Length"))) < limit
        assert edit_copy._bounded_stream_bytes(pdf.Root.Probe, limit) is None


def test_split_liberation_group_refuses_unsupported_drawing_state(tmp_path):
    base = tmp_path / "base.pdf"
    _split_one_page(base, rows=((48, 152),))
    for name, prefix, error in (("clip", b"0 0 320 220 re W n", "clipping"),
                                ("color", b"0 0.5 0.7 0 k", "color space"),
                                ("marked", b"/Span << /ActualText (x) >> BDC EMC", "marked or layered")):
        marked = tmp_path / f"{name}.pdf"
        with pikepdf.open(base) as pdf:
            pdf.pages[0].contents_add(prefix + b"\n", prepend=True)
            pdf.save(marked)
        listing = _substituted(marked, 0)
        groups = _groups(listing)
        assert len(groups) == 1
        with pytest.raises(ValueError, match=error):
            edit_copy_preview(_split_request(marked, listing, groups[0], index=0))
    # Custom character spacing either removes the line choice or is refused at preview.
    spaced = tmp_path / "spaced.pdf"
    with pikepdf.open(base) as pdf:
        pdf.pages[0].contents_add(b"BT 1.5 Tc ET\n", prepend=True)
        pdf.save(spaced)
    listing = _substituted(spaced, 0)
    for group in _groups(listing):
        with pytest.raises(ValueError, match="spacing"):
            edit_copy_preview(_split_request(spaced, listing, group, index=0))


def test_split_liberation_group_keeps_underlay_and_refuses_hidden_member_or_later_cover(tmp_path):
    underlay, output = tmp_path / "underlay.pdf", tmp_path / "out.pdf"

    def blue_panel(canvas):
        canvas.setFillColorRGB(.8, .9, 1)
        canvas.rect(40, 135, 200, 40, stroke=0, fill=1)
        canvas.setFillColorRGB(0, 0, 0)

    _split_one_page(underlay, rows=((48, 152),), before=blue_panel)
    listing = _substituted(underlay, 0)
    spec = _split_request(underlay, listing, _groups(listing)[0], index=0)
    preview = edit_copy_preview(spec)
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pdfium.PdfDocument(underlay) as prior, pdfium.PdfDocument(output) as edited:
        before = prior[0].render(scale=2).to_pil().convert("RGB")
        after = edited[0].render(scale=2).to_pil().convert("RGB")
    for point in ((400, 150), (200, 164), (200, 100)):
        assert after.getpixel(point) == before.getpixel(point) != (255, 255, 255)

    def black_behind_first_member(canvas):
        canvas.setFillColorRGB(0, 0, 0)
        canvas.rect(46, 148, 34, 20, stroke=0, fill=1)

    hidden = tmp_path / "hidden.pdf"
    _split_one_page(hidden, rows=((48, 152),), before=black_behind_first_member)
    listing = _substituted(hidden, 0)
    assert len(_groups(listing)) == 1
    with pytest.raises(ValueError, match="not visibly printed"):
        edit_copy_preview(_split_request(hidden, listing, _groups(listing)[0], index=0))

    def white_cover(canvas):
        canvas.setFillColorRGB(1, 1, 1)
        canvas.rect(40, 140, 120, 28, stroke=0, fill=1)

    covered = tmp_path / "covered.pdf"
    _split_one_page(covered, rows=((48, 152),), after=white_cover)
    listing = _substituted(covered, 0)
    assert len(_groups(listing)) == 1
    with pytest.raises(ValueError, match="later drawing object"):
        edit_copy_preview(_split_request(covered, listing, _groups(listing)[0], index=0))
