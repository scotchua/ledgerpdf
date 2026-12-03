"""Title/language correction on a separate, ordinary PDF copy."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json
import re
import shutil
import subprocess
import sys
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium
import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from workpaper_engine import document_properties_copy as props
from workpaper_engine.cli import handle


def make_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=(612, 792), invariant=1)
    c.setTitle("Old title")
    c.setAuthor("Author remains")
    c.drawString(72, 700, "First page amount 8,175.00")
    c.showPage()
    c.drawString(72, 650, "Second page stays the same")
    c.showPage()
    c.save()
    with pikepdf.open(path) as pdf:
        pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True, HideToolbar=True)
        pdf.Root.Lang = String("fr")
        annotation = Dictionary(Type=Name.Annot, Subtype=Name.Square,
                                Rect=Array([70, 680, 170, 715]), C=Array([1, 0, 0]))
        pdf.pages[0].obj[Name.Annots] = Array([pdf.make_indirect(annotation)])
        pdf.save(path.with_suffix(".tmp"))
    path.with_suffix(".tmp").replace(path)


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def render(path: Path) -> list[bytes]:
    with pdfium.PdfDocument(str(path)) as doc:
        return [page.render(scale=1.25, may_draw_forms=True).to_pil().convert("RGB").tobytes()
                for page in doc]


def render_poppler(path: Path, directory: Path) -> list[bytes]:
    directory.mkdir()
    subprocess.run(["pdftoppm", "-r", "96", "-png", str(path), str(directory / "page")],
                   check=True, capture_output=True, timeout=20)
    return [Image.open(file).convert("RGB").tobytes()
            for file in sorted(directory.glob("page-*.png"))]


def content(path: Path) -> list[tuple[bytes, tuple, tuple, int]]:
    with pikepdf.open(path) as pdf:
        result = []
        for page in pdf.pages:
            streams = page.obj.Contents
            if isinstance(streams, Stream):
                streams = [streams]
            result.append((b"".join(s.read_bytes() for s in streams), tuple(page.mediabox),
                           tuple(page.cropbox), int(page.obj.get(Name.Rotate, 0))))
        return result


def info(path: Path) -> dict:
    return handle({"cmd": "document_properties_info", "path": str(path)})["result"]


def preview(path: Path, changes: dict, source_hash: str | None = None) -> dict:
    return handle({"cmd": "document_properties_preview", "path": str(path),
                   "source_sha256": source_hash or digest(path), "changes": changes})["result"]


def apply(path: Path, output: Path, changes: dict, plan: dict) -> dict:
    return handle({"cmd": "document_properties_apply", "path": str(path),
                   "source_sha256": digest(path), "changes": changes,
                   "preview_sha256": plan["preview_sha256"], "output": str(output)})["result"]


def refusal(code: str, operation) -> None:
    with pytest.raises(props.DocumentPropertiesRefusal, match="DOC_PROPERTIES_" + code):
        operation()


def test_title_language_copy_preserves_pages_annotations_and_other_properties(tmp_path):
    source, saved = tmp_path / "source.pdf", tmp_path / "corrected.pdf"
    make_pdf(source)
    before = source.read_bytes()
    old_content, old_render = content(source), render(source)
    old = info(source)
    assert old == {"source_sha256": digest(source), "page_count": 2,
                   "title": "Old title", "language": "fr", "display_doc_title": True}
    changes = {"title": "Résumé 🧾", "language": "zh-Hant-TW"}
    plan = preview(source, changes)
    assert plan == preview(source, changes)
    assert plan["changed_fields"] == ["title", "language"]
    result = apply(source, saved, changes, plan)
    assert source.read_bytes() == before
    assert result == {"source_sha256": digest(source), "output_sha256": digest(saved),
                      "page_count": 2, "changed_fields": ["title", "language"]}
    assert content(saved) == old_content
    assert render(saved) == old_render
    if shutil.which("pdftoppm"):
        assert render_poppler(source, tmp_path / "poppler-before") == render_poppler(saved, tmp_path / "poppler-after")
    with pikepdf.open(source) as old_pdf, pikepdf.open(saved) as new_pdf:
        assert str(new_pdf.docinfo.Title) == changes["title"]
        assert str(new_pdf.Root.Lang) == changes["language"]
        assert str(new_pdf.docinfo.Author) == str(old_pdf.docinfo.Author)
        assert str(new_pdf.docinfo.Producer) == str(old_pdf.docinfo.Producer)
        assert dict(new_pdf.Root.ViewerPreferences) == dict(old_pdf.Root.ViewerPreferences)
        assert len(new_pdf.pages[0].Annots) == len(old_pdf.pages[0].Annots) == 1
        assert new_pdf.pages[0].Annots[0].Subtype == Name.Square


def test_selected_unchanged_is_bound_but_not_rewritten_and_all_noop_refuses(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    mixed = preview(source, {"title": "Old title", "language": "en-US"})
    language_only = preview(source, {"language": "en-US"})
    assert mixed == preview(source, {"language": "en-US", "title": "Old title"})
    assert mixed["changed_fields"] == ["language"]
    assert mixed["preview_sha256"] != language_only["preview_sha256"]
    saved = tmp_path / "language.pdf"
    assert apply(source, saved, {"title": "Old title", "language": "en-US"}, mixed)["changed_fields"] == ["language"]
    assert info(saved)["title"] == "Old title"
    refusal("NO_CHANGE", lambda: preview(source, {"title": "Old title", "language": "fr"}))
    refusal("PREVIEW_CHANGED", lambda: apply(source, tmp_path / "wrong.pdf", {"language": "en-US"}, mixed))
    assert not (tmp_path / "wrong.pdf").exists()


def test_add_missing_title_without_changing_language_or_viewer_preference(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        del pdf.docinfo[Name.Title]
        pdf.save(tmp_path / "without-title.pdf")
    (tmp_path / "without-title.pdf").replace(source)
    assert info(source)["title"] is None
    plan = preview(source, {"title": "Accented café"})
    output = tmp_path / "with-title.pdf"
    apply(source, output, {"title": "Accented café"}, plan)
    assert info(output)["title"] == "Accented café"
    assert info(output)["language"] == "fr"
    assert info(output)["display_doc_title"] is True


def test_indirect_info_and_viewer_preferences_compare_by_value(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        pdf.docinfo[Name.Author] = pdf.make_indirect(String("Indirect author"))
        pdf.Root.ViewerPreferences = pdf.make_indirect(Dictionary(
            DisplayDocTitle=True, HideToolbar=True, PrintPageRange=Array([1, 2])))
        pdf.save(tmp_path / "indirect.pdf")
    (tmp_path / "indirect.pdf").replace(source)
    plan = preview(source, {"title": "Different title"})
    output = tmp_path / "corrected.pdf"
    apply(source, output, {"title": "Different title"}, plan)
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert str(new.docinfo.Author) == str(old.docinfo.Author) == "Indirect author"
        assert list(new.Root.ViewerPreferences.PrintPageRange) == list(old.Root.ViewerPreferences.PrintPageRange)
        assert bool(new.Root.ViewerPreferences.HideToolbar) is True


@pytest.mark.parametrize("changes", [
    {"title": ""}, {"title": " title"}, {"title": "title "}, {"title": "x\ny"},
    {"title": "x\u202ey"}, {"title": "x\u200by"}, {"title": "x" * 257},
    {"title": "x\ufffdy"},
    {"language": ""}, {"language": "123"}, {"language": "EN-us"},
    {"language": "en-x-private"}, {"language": "fr-Latn-FR-u-nu-latn"},
    {"language": " en-US"}, {"language": "en--US"}, {"language": "en_US"},
    {"unknown": "value"}, {},
])
def test_invalid_explicit_values(tmp_path, changes):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    refusal("INVALID_VALUE", lambda: preview(source, changes))


def test_stale_source_existing_destination_and_two_independent_copies(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    original = source.read_bytes()
    plan = preview(source, {"title": "New"})
    first, second = tmp_path / "first.pdf", tmp_path / "second.pdf"
    apply(source, first, {"title": "New"}, plan)
    apply(source, second, {"title": "New"}, plan)
    assert source.read_bytes() == original
    assert info(first)["title"] == info(second)["title"] == "New"
    refusal("OUTPUT_EXISTS", lambda: apply(source, first, {"title": "New"}, plan))
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name.Rotate] = 90
        pdf.save(tmp_path / "changed.pdf")
    (tmp_path / "changed.pdf").replace(source)
    refusal("SOURCE_CHANGED", lambda: props.document_properties_preview({
        "path": str(source), "source_sha256": plan["source_sha256"], "changes": {"title": "New"}}))
    assert not (tmp_path / "unpublished.pdf").exists()


def test_changed_during_publication_never_creates_output(tmp_path, monkeypatch):
    source, output = tmp_path / "source.pdf", tmp_path / "output.pdf"
    make_pdf(source)
    plan = preview(source, {"language": "en-US"})
    real_publish = props.publish_new_pdf

    def changed_file(destination, data, *, before_publish):
        with pikepdf.open(source) as pdf:
            pdf.docinfo.Author = "changed during publication"
            pdf.save(tmp_path / "mutated.pdf")
        (tmp_path / "mutated.pdf").replace(source)
        return real_publish(destination, data, before_publish=before_publish)

    monkeypatch.setattr(props, "publish_new_pdf", changed_file)
    refusal("SOURCE_CHANGED", lambda: apply(source, output, {"language": "en-US"}, plan))
    assert not output.exists()


def test_destination_created_during_publication_is_never_overwritten(tmp_path, monkeypatch):
    source, output = tmp_path / "source.pdf", tmp_path / "output.pdf"
    make_pdf(source)
    plan = preview(source, {"title": "Changed"})
    real_publish = props.publish_new_pdf
    foreign = b"foreign destination"

    def competing_file(destination, data, *, before_publish):
        output.write_bytes(foreign)
        return real_publish(destination, data, before_publish=before_publish)

    monkeypatch.setattr(props, "publish_new_pdf", competing_file)
    refusal("OUTPUT_EXISTS", lambda: apply(source, output, {"title": "Changed"}, plan))
    assert output.read_bytes() == foreign


@pytest.mark.parametrize("alter", [
    lambda pdf: setattr(pdf.Root, "AcroForm", Dictionary(Fields=Array())),
    lambda pdf: setattr(pdf.Root, "Perms", Dictionary()),
    lambda pdf: setattr(pdf.Root, "OutputIntents", Array()),
    lambda pdf: setattr(pdf.Root, "Metadata", pdf.make_stream(b"<x:xmpmeta/>")),
    lambda pdf: setattr(pdf.Root, "MarkInfo", Dictionary(Marked=True)),
    lambda pdf: setattr(pdf.Root, "AA", Dictionary()),
    lambda pdf: setattr(pdf.Root, "Names", Dictionary()),
    lambda pdf: pdf.docinfo.__setitem__(Name("/GTS_PDFXVersion"), String("PDF/X-1a")),
    lambda pdf: pdf.Root.__setitem__(Name("/WPT_Data"), String("private")),
    lambda pdf: pdf.Root.__setitem__(Name("/OpenAction"), Dictionary(S=Name.JavaScript)),
    lambda pdf: pdf.Root.__setitem__(Name("/ViewerPreferences"), Dictionary(DisplayDocTitle=Name.Yes)),
    lambda pdf: pdf.pages[0].Annots[0].__setitem__(Name.A, Dictionary(S=Name.URI, URI=String("https://example.invalid"))),
    lambda pdf: pdf.Root.__setitem__(Name("/DummySignature"), pdf.make_indirect(Dictionary(Type=Name.Sig))),
])
def test_unsupported_metadata_private_interactive_and_iso_claims(tmp_path, alter):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        alter(pdf)
        pdf.save(tmp_path / "altered.pdf")
    (tmp_path / "altered.pdf").replace(source)
    refusal("UNSUPPORTED_PDF", lambda: info(source))


def test_encrypted_and_malformed_metadata_refused(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        pdf.save(tmp_path / "encrypted.pdf", encryption=pikepdf.Encryption(user="user", owner="owner"))
    refusal("UNSUPPORTED_PDF", lambda: info(tmp_path / "encrypted.pdf"))
    with pikepdf.open(source) as pdf:
        pdf.docinfo[Name.Title] = Array([String("not a title")])
        pdf.save(tmp_path / "ambiguous.pdf")
    refusal("UNSUPPORTED_PDF", lambda: info(tmp_path / "ambiguous.pdf"))
    for previous in ("x" * 257, "bad\u202e title", "bad\ufffd title"):
        with pikepdf.open(source) as pdf:
            pdf.docinfo[Name.Title] = String(previous)
            pdf.save(tmp_path / "bad-existing.pdf")
        refusal("UNSUPPORTED_PDF", lambda: info(tmp_path / "bad-existing.pdf"))


@pytest.mark.parametrize("alter", [
    lambda pdf: pdf.Root.__setitem__(Name("/Custom"),
        Dictionary(Items=Array([Dictionary(Outer=Dictionary(A=Dictionary(S=Name.URI)))]))),
    lambda pdf: pdf.Root.__setitem__(Name("/Custom"),
        Array([Dictionary(Type=Name.Filespec)])),
    lambda pdf: pdf.Root.__setitem__(Name("/Custom"),
        Dictionary(Entries=Array([Dictionary(WPT_Data=String("private"))]))),
    lambda pdf: pdf.pages[0].Annots.append(
        Dictionary(Type=Name.Annot, Subtype=Name.Square, Rect=Array([1, 1, 10, 10]),
                   AA=Dictionary(E=Dictionary(S=Name.JavaScript)))),
])
def test_nested_direct_unsafe_structures_refuse_before_preview(tmp_path, alter):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        alter(pdf)
        pdf.save(tmp_path / "unsafe.pdf")
    (tmp_path / "unsafe.pdf").replace(source)
    refusal("UNSUPPORTED_PDF", lambda: preview(source, {"title": "Safe title"}))


def test_linearized_source_and_oversized_decoded_contents_refuse_before_preview(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    with pikepdf.open(source) as pdf:
        pdf.save(tmp_path / "linearized.pdf", linearize=True)
    refusal("UNSUPPORTED_PDF", lambda: info(tmp_path / "linearized.pdf"))
    with pikepdf.open(source) as pdf:
        payload = b"Q" * (props.MAX_CONTENT_STREAM_DECODED + 1)
        pdf.pages[0].obj.Contents = pdf.make_stream(zlib.compress(payload), Filter=Name.FlateDecode)
        pdf.save(tmp_path / "inflated.pdf")
    refusal("UNSUPPORTED_PDF", lambda: preview(tmp_path / "inflated.pdf", {"title": "New"}))


def test_actual_incremental_revision_and_outline_refuse_before_preview(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    base = source.read_bytes()
    prior_xref = list(re.finditer(rb"startxref\s+(\d+)\s+%%EOF", base))[-1]
    with pikepdf.open(source) as pdf:
        root_id = pdf.Root.objgen[0]
        next_id = int(pdf.trailer.Size)
    object_offset = len(base)
    added_object = (f"\n{next_id} 0 obj\n<< /Title (Incrementally revised title) >>\nendobj\n").encode()
    xref_offset = object_offset + len(added_object)
    revision = (f"xref\n{next_id} 1\n{object_offset + 1:010d} 00000 n \n"
                f"trailer\n<< /Size {next_id + 1} /Root {root_id} 0 R "
                f"/Info {next_id} 0 R /Prev {int(prior_xref.group(1))} >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n").encode()
    incremental = tmp_path / "incremental.pdf"
    incremental.write_bytes(base + added_object + revision)
    with pikepdf.open(incremental, attempt_recovery=False) as pdf:
        assert str(pdf.docinfo.Title) == "Incrementally revised title"
        assert Name("/Prev") in pdf.trailer
    refusal("UNSUPPORTED_PDF", lambda: preview(incremental, {"title": "Corrected"}))

    outlined = tmp_path / "outlined.pdf"
    c = canvas.Canvas(str(outlined), pagesize=(612, 792), invariant=1)
    c.drawString(72, 700, "Outline source")
    c.bookmarkPage("first")
    c.addOutlineEntry("First section", "first")
    c.showPage()
    c.save()
    with pikepdf.open(outlined) as pdf:
        assert Name.Outlines in pdf.Root
    refusal("UNSUPPORTED_PDF", lambda: info(outlined))


def test_lazy_pdf_inspection_errors_are_generic(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    make_pdf(source)

    def raise_private_error(_pdf):
        raise RuntimeError("PRIVATE /client/path/title")

    monkeypatch.setattr(props, "_scan_structures", raise_private_error)
    for operation in (lambda: info(source), lambda: preview(source, {"title": "New"})):
        with pytest.raises(props.DocumentPropertiesRefusal) as caught:
            operation()
        assert "DOC_PROPERTIES_UNSUPPORTED_PDF" in str(caught.value)
        assert "PRIVATE" not in str(caught.value)


def test_cli_envelope(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    assert handle({"cmd": "document_properties_info", "path": str(source)})["ok"] is True
    assert handle({"cmd": "document_properties_preview", "path": str(source),
                   "source_sha256": digest(source), "changes": {"language": "en-US"}})["ok"] is True
    denied = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
                            input=json.dumps({"cmd": "document_properties_preview", "path": str(source),
                                              "source_sha256": digest(source),
                                              "changes": {"title": "PRIVATE\u202eTITLE"}}),
                            text=True, capture_output=True, timeout=10)
    assert denied.returncode == 1
    result = json.loads(denied.stdout)
    assert set(result) == {"ok", "error"}
    assert result["error"].startswith("DOC_PROPERTIES_INVALID_VALUE:")
    assert "PRIVATE" not in denied.stdout and str(source) not in denied.stdout
