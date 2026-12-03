"""Native Edit a copy: selection, visible geometry, provenance and refusals."""
from __future__ import annotations

import base64
import ctypes
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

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
            size = ctypes.c_ulong(0)
            assert raw.FPDFFont_GetFontData(font, None, 0, ctypes.byref(size))
            data = (ctypes.c_ubyte * size.value)()
            copied = ctypes.c_ulong(0)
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


def test_substitution_rejects_style_and_wrong_strategy(tmp_path):
    bold = tmp_path / "bold.pdf"
    pdfmetrics.registerFont(TTFont("LedgerSubsetBold", str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf")))
    canvas = Canvas(str(bold), pagesize=(500, 400), invariant=1)
    canvas.setFont("LedgerSubsetBold", 15)
    canvas.drawString(64, 250, "Styled amount 8,175.00")
    canvas.save()
    assert edit_copy_targets({"path": str(bold), "pageIndex": 0,
                              "fontStrategy": "substitute-vera"})["targets"] == []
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
