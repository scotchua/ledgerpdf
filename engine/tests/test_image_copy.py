"""Native image Edit a copy, including shared draws and review evidence."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
import zlib

from PIL import Image, ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest

from workpaper_engine import session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.cli import handle
from workpaper_engine.image_copy import image_copy_apply, image_copy_preview, image_copy_targets
from workpaper_engine.edit_copy import (edit_copy_apply, edit_copy_preview,
                                        edit_copy_targets, read_edit_provenance)
from workpaper_engine.edit_copy_restore import restore_edit_copy


def _png(path: Path, width: int, height: int, color: tuple[int, int, int]) -> None:
    Image.new("RGB", (width, height), color).save(path)


def _source(path: Path, *, working: bool = False, clipped: bool = False,
            form: bool = False, overlay: bool = False, rotate: bool = False) -> None:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(500, 400))
        if rotate:
            page.obj[Name("/Rotate")] = 90
            page.obj[Name("/CropBox")] = Array([20, 20, 480, 380])
        pdf.add_blank_page(page_size=(500, 400))
        image = pdf.make_stream(bytes((210, 25, 25)) * (100 * 50))
        image[Name("/Type")] = Name("/XObject")
        image[Name("/Subtype")] = Name("/Image")
        image[Name("/Width")] = 100
        image[Name("/Height")] = 50
        image[Name("/ColorSpace")] = Name("/DeviceRGB")
        image[Name("/BitsPerComponent")] = 8
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(ImA=image))
        chunks = []
        for x in (40, 200, 360):
            chunks.append(f"q 100 0 0 50 {x} 250 cm /ImA Do Q\n")
        if overlay:
            chunks.append("0 0 0 rg 205 255 90 35 re f\n")
        if clipped:
            chunks.insert(0, "0 0 500 400 re W n\n")
        page.obj[Name("/Contents")] = pdf.make_stream("".join(chunks).encode())
        if form:
            form_stream = pdf.make_stream(b"q 10 0 0 10 0 0 cm /ImA Do Q")
            form_stream[Name("/Type")] = Name("/XObject")
            form_stream[Name("/Subtype")] = Name("/Form")
            form_stream[Name("/BBox")] = Array([0, 0, 10, 10])
            page.obj[Name("/Resources")][Name("/XObject")][Name("/FmA")] = form_stream
            page.obj[Name("/Contents")] = pdf.make_stream(("".join(chunks) + "/FmA Do\n").encode())
        if working:
            dest = Array([page.obj, Name("/Fit")])
            annots = []
            for name, x in (("ordinary-link", 10), ("wpt-tape-link-0000-0000", 30),
                            ("wpt-tape-link-other", 50)):
                annots.append(pdf.make_indirect(Dictionary(
                    Type=Name("/Annot"), Subtype=Name("/Link"),
                    Rect=Array([x, 10, x + 10, 20]), NM=String(name),
                    Dest=(Array([pdf.pages[1].obj, Name("/Fit")]) if name.endswith("other") else dest))))
            pdf.pages[1].obj[Name("/Annots")] = Array(annots)
            session_store.embed_session(pdf, {
                "formatVersion": 8,
                "pages": [{"id": "pg1", "source": "src", "index": 0, "rotate": 0},
                          {"id": "pg2", "source": "src", "index": 1, "rotate": 0}],
                "sources": [], "marks": [],
                "tapes": [{"id": "tp1", "entries": [{"operator": "+", "amount": "250.00",
                    "source": {"page": "pg1", "rect": [.4, .2, .6, .4]}}]}],
                "footingExceptions": [],
            })
        pdf.save(path)


def _render(path: Path, index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as pdf:
        return pdf[index].render(scale=2).to_pil().convert("RGB")


def _two_page_working(path: Path, old_png: Path) -> None:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    canvas.drawImage(ImageReader(old_png), 40, 250, width=100, height=50)
    canvas.showPage()
    canvas.setFont("Helvetica", 15)
    canvas.drawString(40, 310, "250.00")
    canvas.drawImage(ImageReader(old_png), 40, 250, width=100, height=50)
    canvas.save()
    with pikepdf.open(path) as pdf:
        session_store.embed_session(pdf, {
            "formatVersion": 8,
            "pages": [
                {"id": "pg1", "source": "src", "index": 0, "rotate": 0,
                 "evidenceOrigin": {"fingerprint": "a" * 64, "sourceIndex": 0}},
                {"id": "pg2", "source": "src", "index": 1, "rotate": 0,
                 "evidenceOrigin": {"fingerprint": "b" * 64, "sourceIndex": 1}},
            ],
            "sources": [], "marks": [],
            "tapes": [{"id": "tp1", "entries": [
                {"operator": "+", "amount": "250.00", "source": {
                    "page": "pg1", "rect": [.08, .2, .28, .35], "text": "250.00",
                    "fingerprint": "a" * 64, "sourceIndex": 0}},
                {"operator": "+", "amount": "250.00", "source": {
                    "page": "pg1", "rect": [.08, .2, .28, .35], "text": "250.00",
                    "fingerprint": "a" * 64, "sourceIndex": 0}},
                {"operator": "+", "amount": "250.00", "source": {
                    "page": "pg2", "rect": [.08, .2, .28, .35], "text": "250.00",
                    "fingerprint": "b" * 64, "sourceIndex": 1}},
            ]}],
            "footingExceptions": [{"id": "ex1", "detail": "$250 still open", "page": "pg1"}],
        })
        output = BytesIO()
        pdf.save(output)
    path.write_bytes(output.getvalue())


def _working_save(source: Path, output: Path, session: dict, linked_entries: list[int]) -> None:
    export_binder({
        "sources": {"binder": str(source)},
        "pages": [{"id": "pg1", "source": "binder", "index": 0},
                  {"id": "pg2", "source": "binder", "index": 1}],
        "annotations": [{"kind": "tape", "page": "pg2", "nx": .75, "ny": .7,
                         "lines": ["250.00", "250.00", "250.00", "750.00"],
                         "tape": {"entries": [{"value": 250, "op": "+"}] * 3,
                                  "total": 750},
                         "source_links": [{"entry_index": row, "line_index": row,
                                           "target_page": "pg1", "rect_n": [.08, .2, .28, .35]}
                                          for row in linked_entries]}],
        "bookmarks": [], "session": session, "output": str(output),
    })


def test_one_of_three_shared_image_draws_and_working_evidence(tmp_path):
    source, png, edited, restored, resaved = (tmp_path / name for name in
                                    ("source.pdf", "new.png", "edited.pdf", "restored.pdf", "resaved.pdf"))
    _source(source, working=True)
    _png(png, 200, 100, (20, 60, 215))
    original = source.read_bytes()
    png_hash = sha256(png.read_bytes()).hexdigest()
    listing = image_copy_targets({"path": str(source), "pageIndex": 0, "includePageImage": True})
    assert listing["sha256"] == sha256(original).hexdigest()
    assert listing["pageCount"] == 2 and listing["targetCount"] == 3
    empty_page = image_copy_targets({"path": str(source), "pageIndex": 1})
    assert empty_page["targets"] == [] and empty_page["targetCount"] == 0
    assert empty_page["capped"] is False
    assert listing["capped"] is False and "nextOffset" not in listing
    assert len({t["id"] for t in listing["targets"]}) == 3
    assert all((t["width"], t["height"]) == (100, 50) for t in listing["targets"])
    middle = listing["targets"][1]
    spec = {"path": str(source), "pageIndex": 0, "targetId": middle["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(png),
            "expectedReplacementSha256": png_hash, "includeImages": True}
    preview = image_copy_preview(spec)
    assert preview["replacementSha256"] == png_hash and preview["affectedLinks"] == 1
    assert preview["beforeImage"] and preview["afterImage"]
    applied = image_copy_apply({**spec, "previewId": preview["previewId"],
                                "output": str(edited), "actor": "user"})
    assert source.read_bytes() == original
    assert applied["outputSha256"] == sha256(edited.read_bytes()).hexdigest()
    before, after = _render(source, 0), _render(edited, 0)
    delta = ImageChops.difference(before, after).getbbox()
    assert delta is not None
    assert 395 <= delta[0] <= 410 and 590 <= delta[2] <= 605
    assert _render(source, 1).tobytes() == _render(edited, 1).tobytes()
    with pikepdf.open(edited) as pdf:
        record = read_edit_provenance(pdf)
        assert record["parentSha256"] == listing["sha256"]
        assert "png" not in str(record).lower() and png_hash not in str(record)
        annots = pdf.pages[1].obj[Name("/Annots")]
        assert [str(a[Name("/NM")]) for a in annots] == ["ordinary-link", "wpt-tape-link-other"]
        saved = session_store.read_session(pdf)
        assert saved["payload_intact"] is True and saved["session"]["tapes"][0]["entries"][0]["amount"] == "250.00"
        assert saved["changed_evidence_page_ids"] == ["pg1"]
        xobjects = pdf.pages[0].obj[Name("/Resources")][Name("/XObject")]
        assert len(xobjects) == 2 and xobjects[Name("/ImA")].read_bytes() == bytes((210, 25, 25)) * 5000
        # A new working save captures this edited page's image revision and
        # lets newly rechecked evidence become available again.
        session_store.embed_session(pdf, saved["session"])
        pdf.save(resaved)
    with pikepdf.open(resaved) as pdf:
        recovered = session_store.read_session(pdf)
        assert recovered["payload_intact"] is True
        assert recovered["changed_evidence_page_ids"] == []
        assert recovered["session"]["tapes"][0]["entries"][0]["amount"] == "250.00"
        assert read_edit_provenance(pdf)["kind"] == "image"
    if shutil.which("pdftoppm"):
        for selected, stem in ((source, "source"), (edited, "edited")):
            subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-r", "144", "-png",
                            "-singlefile", str(selected), str(tmp_path / stem)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with Image.open(tmp_path / "source.png") as old, Image.open(tmp_path / "edited.png") as new:
            poppler_delta = ImageChops.difference(old.convert("RGB"), new.convert("RGB")).getbbox()
            assert poppler_delta is not None
            assert 395 <= poppler_delta[0] <= 410 and 590 <= poppler_delta[2] <= 605
    restore_edit_copy({"path": str(edited), "expectedSha256": applied["outputSha256"],
                       "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original
    restored_again = tmp_path / "resaved-restored.pdf"
    restore_edit_copy({"path": str(resaved), "expectedSha256": sha256(resaved.read_bytes()).hexdigest(),
                       "originalPath": str(source), "output": str(restored_again)})
    assert restored_again.read_bytes() == original


@pytest.mark.parametrize("second_kind", ["image", "text"])
def test_cross_page_edit_history_and_partial_relink(tmp_path, second_kind):
    old_png, new_png = tmp_path / "old.png", tmp_path / "new.png"
    _png(old_png, 100, 50, (210, 25, 25))
    _png(new_png, 200, 100, (20, 60, 215))
    original, first, working1, second, working2 = (
        tmp_path / name for name in
        ("original.pdf", "first.pdf", "working1.pdf", "second.pdf", "working2.pdf"))
    _two_page_working(original, old_png)
    image_listing = image_copy_targets({"path": str(original), "pageIndex": 0})
    first_spec = {"path": str(original), "pageIndex": 0,
                  "targetId": image_listing["targets"][0]["id"],
                  "expectedSha256": image_listing["sha256"],
                  "replacementPath": str(new_png),
                  "expectedReplacementSha256": sha256(new_png.read_bytes()).hexdigest()}
    first_preview = image_copy_preview(first_spec)
    first_result = image_copy_apply({**first_spec, "previewId": first_preview["previewId"],
                                     "output": str(first)})
    with pikepdf.open(first) as pdf:
        recovered = session_store.read_session(pdf)
        assert recovered["changed_evidence_page_ids"] == ["pg1"]
        session = recovered["session"]
        session["pages"][0]["evidenceOrigin"] = {
            "fingerprint": first_result["outputSha256"], "sourceIndex": 0}
    _working_save(first, working1, session, [])
    with pikepdf.open(working1) as pdf:
        assert session_store.read_session(pdf)["changed_evidence_page_ids"] == []

    if second_kind == "image":
        listing = image_copy_targets({"path": str(working1), "pageIndex": 1})
        spec = {"path": str(working1), "pageIndex": 1,
                "targetId": listing["targets"][0]["id"],
                "expectedSha256": listing["sha256"],
                "replacementPath": str(new_png),
                "expectedReplacementSha256": sha256(new_png.read_bytes()).hexdigest()}
        preview = image_copy_preview(spec)
        second_result = image_copy_apply({**spec, "previewId": preview["previewId"],
                                          "output": str(second)})
    else:
        listing = edit_copy_targets({"path": str(working1), "pageIndex": 1})
        target = next(item for item in listing["targets"] if item["text"] == "250.00")
        spec = {"path": str(working1), "pageIndex": 1,
                "targetId": target["id"], "expectedSha256": listing["sha256"],
                "replacement": "275.00"}
        preview = edit_copy_preview(spec)
        second_result = edit_copy_apply({**spec, "previewId": preview["previewId"],
                                         "output": str(second)})
    with pikepdf.open(second) as pdf:
        recovered = session_store.read_session(pdf)
        # The immediate-parent record describes page 2, but the cumulative
        # map still knows page 1's earlier edit. Only this edit is newly stale.
        assert recovered["changed_evidence_page_ids"] == ["pg2"]
        record = read_edit_provenance(pdf)
        assert set(record["evidenceRevisions"]) == {"pg1", "pg2"}
        session = recovered["session"]
        session["pages"][1]["evidenceOrigin"] = {
            "fingerprint": second_result["outputSha256"], "sourceIndex": 1}
        # Relink one of two rows on page 1. The other retains its old source
        # fingerprint and must remain unavailable after the working save.
        entries = session["tapes"][0]["entries"]
        entries[0]["source"]["fingerprint"] = session["pages"][0]["evidenceOrigin"]["fingerprint"]
    _working_save(second, working2, session, [0])
    with pikepdf.open(working2) as pdf:
        recovered = session_store.read_session(pdf)
        assert recovered["changed_evidence_page_ids"] == []
        session = recovered["session"]
        entries = session["tapes"][0]["entries"]
        identity = session["pages"][0]["evidenceOrigin"]
        assert entries[0]["source"]["fingerprint"] == identity["fingerprint"]
        assert entries[1]["source"]["fingerprint"] != identity["fingerprint"]
        assert session["footingExceptions"][0]["detail"] == "$250 still open"
        assert [e["amount"] for e in entries] == ["250.00"] * 3
        assert set(read_edit_provenance(pdf)["evidenceRevisions"]) == {"pg1", "pg2"}
    restored_second = tmp_path / "restore-second.pdf"
    restore_edit_copy({"path": str(second), "expectedSha256": second_result["outputSha256"],
                       "originalPath": str(working1), "output": str(restored_second)})
    assert restored_second.read_bytes() == working1.read_bytes()
    restored_first = tmp_path / "restore-first.pdf"
    restore_edit_copy({"path": str(first), "expectedSha256": first_result["outputSha256"],
                       "originalPath": str(original), "output": str(restored_first)})
    assert restored_first.read_bytes() == original.read_bytes()


def test_limits_stale_inputs_and_no_output_on_refusal(tmp_path):
    source, png = tmp_path / "source.pdf", tmp_path / "new.png"
    _source(source)
    _png(png, 200, 100, (20, 60, 215))
    listing = image_copy_targets({"path": str(source), "pageIndex": 0, "targetOffset": 1,
                                  "targetLimit": 1})
    assert len(listing["targets"]) == 1 and listing["capped"] and listing["nextOffset"] == 2
    target = listing["targets"][0]
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(png)}
    preview = image_copy_preview(spec)
    output = tmp_path / "out.pdf"
    with pytest.raises(ValueError, match="Reopen the replacement PNG"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pytest.raises(ValueError, match="preview changed"):
        image_copy_apply({**spec, "expectedReplacementSha256": sha256(png.read_bytes()).hexdigest(),
                          "previewId": "0" * 64, "output": str(output)})
    _png(png, 200, 100, (1, 2, 3))
    with pytest.raises(ValueError, match="changed"):
        image_copy_apply({**spec, "expectedReplacementSha256": preview["replacementSha256"],
                          "previewId": preview["previewId"], "output": str(output)})
    assert not output.exists()
    _png(png, 50, 100, (20, 60, 215))
    with pytest.raises(ValueError, match="aspect ratio"):
        image_copy_preview(spec)
    _png(png, 200, 100, (20, 60, 215))
    with pytest.raises(ValueError, match="source changed"):
        image_copy_preview({**spec, "expectedSha256": "0" * 64})
    assert not output.exists()
    output.write_bytes(b"existing file")
    with pytest.raises(FileExistsError, match="new filename"):
        image_copy_apply({**spec, "expectedReplacementSha256": sha256(png.read_bytes()).hexdigest(),
                          "previewId": preview["previewId"], "output": str(output)})
    assert output.read_bytes() == b"existing file"


def test_cli_and_replacement_png_refusals(tmp_path):
    source, png = tmp_path / "source.pdf", tmp_path / "new.png"
    _source(source)
    _png(png, 200, 100, (20, 60, 215))
    listing = handle({"cmd": "image_copy_targets", "path": str(source), "pageIndex": 0})
    assert listing["ok"] is True and len(listing["result"]["targets"]) == 3
    target = listing["result"]["targets"][0]
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["result"]["sha256"], "replacementPath": str(png)}
    assert handle({"cmd": "image_copy_preview", **spec})["ok"] is True
    Image.new("RGBA", (200, 100), (1, 2, 3, 128)).save(png)
    with pytest.raises(ValueError, match="8-bit RGB"):
        image_copy_preview(spec)
    # A truecolor 16-bit PNG can appear as RGB after Pillow decodes it. The
    # admission check must inspect IHDR rather than trusting the converted mode.
    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body))
    png.write_bytes(b"\x89PNG\r\n\x1a\n" +
                    chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 16, 2, 0, 0, 0)) +
                    chunk(b"IDAT", zlib.compress(b"\x00\x00\x01\x00\x02\x00\x03")) +
                    chunk(b"IEND", b""))
    with pytest.raises(ValueError, match="actual 8-bit RGB"):
        image_copy_preview(spec)


@pytest.mark.parametrize("flag,value", [
    ("/OC", Name("/OptionalLayer")),
    ("/Interpolate", True),
    ("/Intent", Name("/RelativeColorimetric")),
])
def test_source_image_visibility_or_rendering_override_refused(tmp_path, flag, value):
    source = tmp_path / "source.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name("/Resources")][Name("/XObject")][Name("/ImA")][Name(flag)] = value
        pdf.save(tmp_path / "blocked.pdf")
    listing = image_copy_targets({"path": str(tmp_path / "blocked.pdf"), "pageIndex": 0})
    assert listing["targets"] == [] and listing["targetCount"] == 0


def test_png_rechecked_immediately_before_publication(tmp_path, monkeypatch):
    import workpaper_engine.image_copy as module

    source, png, output = (tmp_path / name for name in ("source.pdf", "new.png", "out.pdf"))
    _source(source)
    _png(png, 200, 100, (20, 60, 215))
    listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    spec = {"path": str(source), "pageIndex": 0, "targetId": listing["targets"][0]["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(png),
            "expectedReplacementSha256": sha256(png.read_bytes()).hexdigest()}
    preview = image_copy_preview(spec)
    actual_publish = module.publish_new_pdf

    def changed_before_publish(destination, data, *, before_publish):
        _png(png, 200, 100, (1, 2, 3))
        return actual_publish(destination, data, before_publish=before_publish)

    monkeypatch.setattr(module, "publish_new_pdf", changed_before_publish)
    with pytest.raises(ValueError, match="changed"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert not output.exists()


@pytest.mark.parametrize("marker,reason", [("/Perms", "Signed"),
                                          ("/StructTreeRoot", "tagged")])
def test_signed_or_tagged_source_refused(tmp_path, marker, reason):
    source = tmp_path / "source.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        pdf.Root[Name(marker)] = pdf.make_indirect(Dictionary())
        pdf.save(tmp_path / "blocked.pdf")
    with pytest.raises(ValueError, match=reason):
        image_copy_targets({"path": str(tmp_path / "blocked.pdf"), "pageIndex": 0})


def test_encrypted_source_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        pdf.save(tmp_path / "encrypted.pdf", encryption=pikepdf.Encryption(owner="owner", user="viewer"))
    with pytest.raises(ValueError, match="Encrypted"):
        image_copy_targets({"path": str(tmp_path / "encrypted.pdf"), "pageIndex": 0})


def test_rotated_cropped_page_and_reportlab_source(tmp_path):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    original_png, replacement_png, source = (tmp_path / name for name in
                                             ("old.png", "new.png", "source.pdf"))
    _png(original_png, 100, 50, (210, 25, 25))
    _png(replacement_png, 200, 100, (20, 60, 215))
    canvas = Canvas(str(source), pagesize=(500, 400), invariant=1)
    for x in (40, 200, 360):
        canvas.drawImage(ImageReader(original_png), x, 250, width=100, height=50)
    canvas.save()
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.pages[0].obj[Name("/CropBox")] = Array([20, 20, 480, 380])
        pdf.save(tmp_path / "rotated.pdf")
    rotated = tmp_path / "rotated.pdf"
    listing = image_copy_targets({"path": str(rotated), "pageIndex": 0})
    assert len(listing["targets"]) == 3
    assert all(0 <= v <= 1 for t in listing["targets"] for v in t["rect"])
    chosen = listing["targets"][1]
    spec = {"path": str(rotated), "pageIndex": 0, "targetId": chosen["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(replacement_png),
            "expectedReplacementSha256": sha256(replacement_png.read_bytes()).hexdigest()}
    preview = image_copy_preview(spec)
    output = tmp_path / "rotated-edited.pdf"
    image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert _render(rotated, 0).size == _render(output, 0).size
    assert ImageChops.difference(_render(rotated, 0), _render(output, 0)).getbbox() is not None


@pytest.mark.parametrize("kwargs,reason", [
    ({"clipped": True}, "clipping"),
    ({"form": True}, "Nested Form"),
    ({"overlay": True}, "covers"),
])
def test_unsafe_page_refused(tmp_path, kwargs, reason):
    source, png = tmp_path / "source.pdf", tmp_path / "new.png"
    _source(source, **kwargs)
    _png(png, 200, 100, (20, 60, 215))
    if kwargs.get("overlay"):
        listing = image_copy_targets({"path": str(source), "pageIndex": 0})
        spec = {"path": str(source), "pageIndex": 0, "targetId": listing["targets"][1]["id"],
                "expectedSha256": listing["sha256"], "replacementPath": str(png)}
        with pytest.raises(ValueError, match=reason):
            image_copy_preview(spec)
    else:
        with pytest.raises(ValueError, match=reason):
            image_copy_targets({"path": str(source), "pageIndex": 0})
