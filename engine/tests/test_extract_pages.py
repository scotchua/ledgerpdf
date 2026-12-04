"""Source-preserving page extraction and independent-viewer acceptance."""
from hashlib import sha256
import shutil
import subprocess

from PIL import Image, ImageChops
import pikepdf
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import extract_pages as extract
from workpaper_engine.page_labels import explicit_page_labels, write_page_labels


def fixture_pdf(path):
    drawing = Canvas(str(path), invariant=1, pagesize=(420.5, 600.25))
    for i in range(4):
        drawing.setFillColorRGB(0.14 * i, 0.25, 0.55)
        drawing.drawString(60, 400, f"Native figure {i + 1}")
        image = Image.new("RGB", (19, 12), (230, 35 * i, 44))
        drawing.drawImage(ImageReader(image), 65 + i, 140, 110, 45)
        drawing.showPage()
    drawing.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[1].Rotate = 90
        pdf.pages[1].CropBox = [15.5, 10, 385.25, 590]
        pdf.pages[2].Rotate = 270
        write_page_labels(pdf, ["i", "WP-42", "WP-42", "Appendix"])
        pdf.save(path)


def command(path, indices):
    info = extract.extract_info({"path": str(path)})
    return {"path": str(path), "source_sha256": info["source_sha256"], "page_indices": indices}


def save(cmd, target):
    preview = extract.extract_selection(cmd, apply=False)
    return extract.extract_selection({**cmd, "preview_id": preview["preview_id"],
                                      "output_path": str(target)}, apply=True)


def test_reordered_extract_preserves_only_saved_ocr_classification(tmp_path):
    from workpaper_engine.text import extract_text
    source, target = tmp_path / "input.pdf", tmp_path / "extracted.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[1].obj.WPT_SearchableCopy = pikepdf.Dictionary(
            Version=1, Backend=pikepdf.String("tesseract"), SourceSha256=pikepdf.String("a" * 64),
            Extra=pikepdf.String("private draft value"))
        pdf.save(source)
    save(command(source, [1, 0]), target)
    with pikepdf.open(target) as pdf:
        assert set(pdf.pages[0].obj.WPT_SearchableCopy.keys()) == {"/Version", "/Backend"}
        assert "/WPT_SearchableCopy" not in pdf.pages[1].obj
    result = extract_text({"path": str(target), "words": False})
    assert [p["source"] for p in result["pages"]] == ["ocr", "pdf"]


def test_partial_reordered_selection_preserves_exact_pages_and_labels(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    before = source.read_bytes()
    cmd = command(source, [2, 1, 0])
    result = save(cmd, target)
    assert source.read_bytes() == before
    assert result["output_sha256"] == sha256(target.read_bytes()).hexdigest()
    assert result["labels"] == ["WP-42", "WP-42", "i"]
    with pikepdf.open(source) as original, pikepdf.open(target) as copy:
        assert explicit_page_labels(copy) == {0: "WP-42", 1: "WP-42", 2: "i"}
        assert [extract._signature(p) for p in copy.pages] == [extract._signature(original.pages[i]) for i in [2, 1, 0]]
        assert list(copy.pages[1].CropBox) == list(original.pages[1].CropBox)
        assert b"Native figure 3" in copy.pages[0].Contents.read_bytes()
        assert sum(obj.get("/Type") == pikepdf.Name.Page for obj in copy.objects
                   if isinstance(obj, pikepdf.Dictionary)) == 3


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="Poppler is unavailable")
def test_second_renderer_matches_raster_vector_and_mixed_rotations(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    indices = [2, 0, 1]
    save(command(source, indices), target)
    for path in (source, target):
        subprocess.run(["pdftoppm", "-cropbox", "-png", "-r", "120", str(path), str(path.with_suffix(""))],
                       check=True, capture_output=True)
    for output_index, source_index in enumerate(indices):
        with Image.open(tmp_path/f"source-{source_index+1}.png") as old, Image.open(tmp_path/f"extract-{output_index+1}.png") as new:
            assert new.size == old.size
            assert ImageChops.difference(old.convert("RGB"), new.convert("RGB")).getbbox() is None


@pytest.mark.parametrize("indices", [[], [True], [0, 0], [-1], [4], [1.0], [0]*101])
def test_invalid_selections_create_nothing(tmp_path, indices):
    source, target = tmp_path / "source.pdf", tmp_path / "bad.pdf"
    fixture_pdf(source)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_INVALID_PAGES"):
        extract.extract_selection({**command(source, indices), "output_path": str(target)}, apply=True)
    assert not target.exists()


def test_preview_binds_order_source_and_exclusive_output(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "out.pdf"
    fixture_pdf(source)
    cmd = command(source, [2, 0])
    preview = extract.extract_selection(cmd, apply=False)
    req = {**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_SOURCE_CHANGED"):
        extract.extract_selection({**req, "page_indices": [0, 2]}, apply=True)
    assert not target.exists()
    target.write_bytes(b"existing destination")
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_OUTPUT_EXISTS"):
        extract.extract_selection(req, apply=True)
    assert target.read_bytes() == b"existing destination"
    source.write_bytes(source.read_bytes()+b"\n% updated\n")
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_SOURCE_CHANGED"):
        extract.extract_selection(req, apply=True)


@pytest.mark.parametrize("kind", ["form", "layered", "signed", "private", "hidden-page"])
def test_unsupported_sources_and_reachable_omitted_pages_refuse(tmp_path, kind):
    source, target = tmp_path / "source.pdf", tmp_path / "copy.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        if kind == "form":
            pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array())
        elif kind == "layered":
            pdf.Root.OCProperties = pikepdf.Dictionary()
        elif kind == "signed":
            pdf.Root.Perms = pikepdf.Dictionary()
        elif kind == "private":
            pdf.attachments["workpaper.session.json"] = b"synthetic private record"
        else:
            pdf.pages[0].Resources["/UnusedPageReference"] = pdf.pages[2].obj
        pdf.save(source)
    original = source.read_bytes()
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF|EXTRACT_VERIFY_FAILED"):
        save(command(source, [0]), target)
    assert not target.exists() and source.read_bytes() == original


def test_source_replaced_right_before_publish(tmp_path, monkeypatch):
    source, target = tmp_path / "source.pdf", tmp_path / "copy.pdf"
    fixture_pdf(source)
    cmd = command(source, [1])
    publisher = extract.publish_new_pdf

    def raced(path, data, *, before_publish):
        def swap():
            source.write_bytes(source.read_bytes() + b"\n% revised\n")
            before_publish()
        return publisher(path, data, before_publish=swap)

    monkeypatch.setattr(extract, "publish_new_pdf", raced)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_SOURCE_CHANGED"):
        save(cmd, target)
    assert not target.exists() and not list(tmp_path.glob(".ledgerpdf-edit-*"))

def test_unused_shared_images_and_xobject_metadata_stay_out_of_copy(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    sentinel = b"SYNTHETIC RESOURCE PRIVATE COMMENT"
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        shared = pikepdf.Dictionary(Font=pdf.pages[0].Resources.Font, XObject=pikepdf.Dictionary())
        for page in pdf.pages:
            image_name, image = next(iter(page.Resources.XObject.items()))
            shared.XObject[image_name] = image
            image.Metadata = pdf.make_stream(sentinel)
            image.PieceInfo = pikepdf.Dictionary(App=pikepdf.Dictionary(Private=pikepdf.String(sentinel)))
            del page.obj["/Resources"]
        pdf.Root.Pages.Resources = pdf.make_indirect(shared)
        all_images = {image.read_bytes() for _, image in shared.XObject.items()}
        assert len(all_images) == 4
        pdf.save(source)
    save(command(source, [2]), target)
    with pikepdf.open(target) as output:
        images = [obj for obj in output.objects if isinstance(obj, pikepdf.Stream)
                  and obj.get("/Subtype") == pikepdf.Name.Image]
        assert len(images) == 1 and images[0].read_bytes() in all_images
        assert all("/Metadata" not in image and "/PieceInfo" not in image for image in images)
        assert all(sentinel not in stream.read_bytes() for stream in output.objects
                   if isinstance(stream, pikepdf.Stream))


def test_nested_forms_preserve_visible_contents(tmp_path):
    source, target = tmp_path / "form-graphic.pdf", tmp_path / "extract.pdf"
    drawing = Canvas(str(source), invariant=1, pagesize=(400, 600))
    drawing.beginForm("badge")
    drawing.setFont("Helvetica", 12)
    drawing.drawString(10, 12, "Native text in nested form")
    drawing.endForm()
    drawing.doForm("badge")
    drawing.showPage()
    drawing.drawString(30, 100, "Second page")
    drawing.save()
    saved = save(command(source, [0]), target)
    assert saved["page_indices"] == [0]


def test_retained_form_with_private_omitted_image_reference_refuses(tmp_path):
    source, target = tmp_path / "form-private.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        first_image = next(iter(pdf.pages[0].Resources.XObject.values()))
        omitted_image = next(iter(pdf.pages[1].Resources.XObject.values()))
        form = pdf.make_stream(b"q /Visible Do Q")
        form.Type = pikepdf.Name.XObject
        form.Subtype = pikepdf.Name.Form
        form.FormType = 1
        form.BBox = pikepdf.Array([0, 0, 200, 100])
        form.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Visible=first_image))
        form.PrivateImage = omitted_image
        pdf.pages[0].Resources.XObject["/RetainedForm"] = form
        original = pdf.pages[0].Contents.read_bytes()
        pdf.pages[0].Contents = pdf.make_stream(original + b"\n/RetainedForm Do\n")
        pdf.save(source)
    prior = source.read_bytes()
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF|EXTRACT_VERIFY_FAILED"):
        save(command(source, [0]), target)
    assert not target.exists() and source.read_bytes() == prior


def test_direct_nested_resource_metadata_is_removed(tmp_path):
    source, target = tmp_path / "direct-metadata.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    sentinel = b"SYNTHETIC DIRECT RESOURCE METADATA"
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.Resources.Properties = pikepdf.Dictionary(
            Plain=pikepdf.Dictionary(Type=pikepdf.Name.Artifact,
                                      Metadata=pdf.make_stream(sentinel),
                                      PieceInfo=pikepdf.Dictionary(Private=pikepdf.String(sentinel))))
        page.Resources.ExtGState = pikepdf.Dictionary(
            GS1=pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=1,
                                   Metadata=pdf.make_stream(sentinel),
                                   PieceInfo=pikepdf.Dictionary(Private=pikepdf.String(sentinel))))
        page.Contents = pdf.make_stream(page.Contents.read_bytes() +
                                        b"\n/Artifact /Plain BDC\n/GS1 gs\nEMC\n")
        pdf.save(source)
    save(command(source, [0]), target)
    with pikepdf.open(target) as copied:
        resources = copied.pages[0].Resources
        for direct in (resources.Properties.Plain, resources.ExtGState.GS1):
            assert "/Metadata" not in direct and "/PieceInfo" not in direct
        assert all(sentinel not in stream.read_bytes() for stream in copied.objects
                   if isinstance(stream, pikepdf.Stream))


@pytest.mark.parametrize("table,name", [("Properties", "Plain"), ("ExtGState", "GS1")])
def test_unknown_direct_resource_payload_refuses(tmp_path, table, name):
    source, target = tmp_path / "direct-private.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        table_value = pikepdf.Dictionary()
        table_value[pikepdf.Name('/' + name)] = pikepdf.Dictionary(
            Type=pikepdf.Name.ExtGState if table == "ExtGState" else pikepdf.Name.Artifact,
            Private=pikepdf.String("synthetic private property"))
        page.Resources[pikepdf.Name('/' + table)] = table_value
        operation = b"/GS1 gs" if table == "ExtGState" else b"/Artifact /Plain BDC EMC"
        page.Contents = pdf.make_stream(page.Contents.read_bytes() + b"\n" + operation + b"\n")
        pdf.save(source)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF|EXTRACT_VERIFY_FAILED"):
        save(command(source, [0]), target)
    assert not target.exists()


@pytest.mark.parametrize("key", ["/Alternates", "/F", "/PrivatePayload"])
def test_retained_image_alternate_external_or_private_key_refuses(tmp_path, key):
    source, target = tmp_path / "image-extra.pdf", tmp_path / "extract.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        image = next(iter(pdf.pages[0].Resources.XObject.values()))
        image[pikepdf.Name(key)] = pikepdf.String("synthetic extra resource")
        pdf.save(source)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF|EXTRACT_VERIFY_FAILED"):
        save(command(source, [0]), target)
    assert not target.exists()


def test_unexpected_pdf_structures_have_stable_coded_errors(tmp_path):
    source = tmp_path / "structure.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Contents = pikepdf.Array([pdf.pages[0].Contents, None])
        pdf.save(source)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF"):
        save(command(source, [0]), tmp_path / "out.pdf")
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.Root.MarkInfo = pikepdf.String("invalid shape")
        pdf.save(source)
    with pytest.raises(extract.ExtractRefusal, match="EXTRACT_UNSUPPORTED_PDF"):
        extract.extract_info({"path": str(source)})


def test_closed_bookmark_with_all_children_omitted(tmp_path):
    source, target = tmp_path / "outline.pdf", tmp_path / "copy.pdf"
    fixture_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as outline:
            parent = pikepdf.OutlineItem("Retained parent", 0)
            parent.is_closed = True
            parent.children.append(pikepdf.OutlineItem("Omitted child", 1))
            outline.root.append(parent)
        pdf.save(source)
    result = save(command(source, [0]), target)
    assert result["omitted_bookmarks"] == 1
    with pikepdf.open(target) as pdf, pdf.open_outline() as outline:
        assert [(item.title, len(item.children)) for item in outline.root] == [("Retained parent", 0)]
