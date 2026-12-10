from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest

from workpaper_engine.sanitize_copy import sanitize_copy, SanitizeRefusal


def test_embedded_file_bytes_gone(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))

    embedded_bytes = b"secret payload"
    file_stream = pikepdf.Stream(pdf, embedded_bytes)
    filespec = pikepdf.Dictionary(
        Type=pikepdf.Name.Filespec,
        F=pikepdf.String("secret.txt"),
        EF=pikepdf.Dictionary(F=file_stream),
    )
    embedded_names = pikepdf.Array([
        pikepdf.String("secret.txt"),
        pdf.make_indirect(filespec),
    ])
    names_dict = pikepdf.Dictionary()
    names_dict["/EmbeddedFiles"] = pdf.make_indirect(
        pikepdf.Dictionary(Names=embedded_names)
    )
    pdf.Root["/Names"] = pdf.make_indirect(names_dict)

    source = tmp_path / "source.pdf"
    pdf.save(source)
    pdf.close()

    output = tmp_path / "output.pdf"
    sanitize_copy({"path": str(source), "output_path": str(output)})

    out_bytes = output.read_bytes()
    assert embedded_bytes not in out_bytes


def test_optional_content_kept(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    oc_props = pikepdf.Dictionary()
    pdf.Root["/OCProperties"] = pdf.make_indirect(oc_props)

    source = tmp_path / "source.pdf"
    pdf.save(source)
    pdf.close()

    output = tmp_path / "output.pdf"
    result = sanitize_copy({"path": str(source), "output_path": str(output)})
    assert result["optional_content"] is True

    out_pdf = pikepdf.open(output)
    assert "/OCProperties" in out_pdf.Root
    out_pdf.close()


def test_js_and_launch_actions_removed(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))

    js_action = pikepdf.Dictionary(
        S=pikepdf.Name.JavaScript,
        JS=pikepdf.String("app.alert('hi')"),
    )
    js_annot = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name.Text,
        Rect=pikepdf.Array([50, 50, 150, 150]),
        Contents=pikepdf.String("JS note"),
        A=pdf.make_indirect(js_action),
    )

    launch_action = pikepdf.Dictionary(
        S=pikepdf.Name.Launch,
        F=pikepdf.String("calc.exe"),
    )
    launch_annot = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name.Text,
        Rect=pikepdf.Array([200, 200, 300, 300]),
        Contents=pikepdf.String("Launch note"),
        A=pdf.make_indirect(launch_action),
    )

    page = pdf.pages[0]
    page.obj["/Annots"] = pdf.make_indirect(
        pikepdf.Array([
            pdf.make_indirect(js_annot),
            pdf.make_indirect(launch_annot),
        ])
    )

    source = tmp_path / "source.pdf"
    pdf.save(source)
    pdf.close()

    output = tmp_path / "output.pdf"
    sanitize_copy({"path": str(source), "output_path": str(output)})

    out_pdf = pikepdf.open(output)
    out_page = out_pdf.pages[0].obj
    annots = out_page.get("/Annots", [])
    assert len(annots) == 2
    for annot in annots:
        assert "/A" not in annot
        assert annot.get("/Subtype") == pikepdf.Name.Text
    out_pdf.close()


def test_page_content_unchanged(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))

    page = pdf.pages[0]
    original_stream = b"BT /F1 12 Tf 100 700 Td (Hello) Tj ET"
    page.obj["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, original_stream))

    source = tmp_path / "source.pdf"
    pdf.save(source)
    pdf.close()

    output = tmp_path / "output.pdf"
    sanitize_copy({"path": str(source), "output_path": str(output)})

    out_pdf = pikepdf.open(output)
    out_page = out_pdf.pages[0].obj
    contents = out_page.get("/Contents")
    assert isinstance(contents, pikepdf.Stream)
    assert contents.read_bytes() == original_stream
    out_pdf.close()


def test_existing_output_refused(tmp_path):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    source = tmp_path / "source.pdf"
    pdf.save(source)
    pdf.close()

    output = tmp_path / "output.pdf"
    output.write_bytes(b"existing content")
    original_bytes = output.read_bytes()

    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({"path": str(source), "output_path": str(output)})
    assert "exists" in str(exc_info.value).lower()
    assert output.read_bytes() == original_bytes


def test_malformed_pdf_refused(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf at all")
    output = tmp_path / "output.pdf"

    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({"path": str(bad), "output_path": str(output)})
    assert "SANITIZE_UNSUPPORTED_PDF" in str(exc_info.value)


def test_encrypted_refused(tmp_path):
    enc_path = tmp_path / "encrypted.pdf"
    enc_pdf = pikepdf.Pdf.new()
    enc_pdf.add_blank_page(page_size=(612, 792))
    enc_pdf.save(
        enc_path,
        encryption=pikepdf.Encryption(owner="owner", user="user"),
    )
    enc_pdf.close()
    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({
            "path": str(enc_path),
            "output_path": str(tmp_path / "out.pdf"),
        })
    assert "encrypted" in str(exc_info.value).lower()


def test_signed_perms_refused(tmp_path):
    signed_path = tmp_path / "signed.pdf"
    spdf = pikepdf.Pdf.new()
    spdf.add_blank_page(page_size=(612, 792))
    spdf.Root["/Perms"] = spdf.make_indirect(pikepdf.Dictionary())
    spdf.save(signed_path)
    spdf.close()
    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({
            "path": str(signed_path),
            "output_path": str(tmp_path / "out.pdf"),
        })
    assert "signed" in str(exc_info.value).lower()


def test_signed_sigflags_refused(tmp_path):
    sig_path = tmp_path / "sig.pdf"
    sigpdf = pikepdf.Pdf.new()
    sigpdf.add_blank_page(page_size=(612, 792))
    sigpdf.Root["/AcroForm"] = sigpdf.make_indirect(
        pikepdf.Dictionary(SigFlags=1)
    )
    sigpdf.save(sig_path)
    sigpdf.close()
    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({
            "path": str(sig_path),
            "output_path": str(tmp_path / "out.pdf"),
        })
    assert "signed" in str(exc_info.value).lower()
