from hashlib import sha256

import pikepdf
import pytest

from workpaper_engine.sanitize_copy import sanitize_copy, SanitizeRefusal


def test_sanitize_copy(tmp_path):
    # Build a PDF with various features
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))

    # Set docinfo title and author
    pdf.docinfo["/Title"] = "Test Title"
    pdf.docinfo["/Author"] = "Author"

    # Add XMP metadata stream
    xmp = b'<?xpacket begin="\xc2\xa0" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    metadata_stream = pikepdf.Stream(pdf, xmp)
    metadata_stream["/Type"] = pikepdf.Name.Metadata
    metadata_stream["/Subtype"] = pikepdf.Name.XML
    pdf.Root["/Metadata"] = pdf.make_indirect(metadata_stream)

    # Add OpenAction with JavaScript
    js_action = pikepdf.Dictionary(
        S=pikepdf.Name.JavaScript,
        JS=pikepdf.String("app.alert('hi')"),
    )
    pdf.Root["/OpenAction"] = pdf.make_indirect(js_action)

    # Add /AA on catalog
    catalog_aa = pikepdf.Dictionary(
        WillClose=pikepdf.Dictionary(
            S=pikepdf.Name.JavaScript,
            JS=pikepdf.String("..."),
        )
    )
    pdf.Root["/AA"] = pdf.make_indirect(catalog_aa)

    # Add /AA on page
    page = pdf.pages[0]
    page_aa = pikepdf.Dictionary(
        Open=pikepdf.Dictionary(
            S=pikepdf.Name.JavaScript,
            JS=pikepdf.String("..."),
        )
    )
    page.obj["/AA"] = pdf.make_indirect(page_aa)

    # Add an embedded file via /Names /EmbeddedFiles
    file_stream = pikepdf.Stream(pdf, b"hello")
    filespec = pikepdf.Dictionary(
        Type=pikepdf.Name.Filespec,
        F=pikepdf.String("test.txt"),
        EF=pikepdf.Dictionary(F=file_stream),
    )
    embedded_names = pikepdf.Array([
        pikepdf.String("test.txt"),
        pdf.make_indirect(filespec),
    ])
    names_dict = pikepdf.Dictionary()
    names_dict["/EmbeddedFiles"] = pdf.make_indirect(
        pikepdf.Dictionary(Names=embedded_names)
    )
    pdf.Root["/Names"] = pdf.make_indirect(names_dict)

    # Add /JavaScript in /Names
    js_names = pikepdf.Array([
        pikepdf.String("script1"),
        pdf.make_indirect(
            pikepdf.Dictionary(
                S=pikepdf.Name.JavaScript,
                JS=pikepdf.String("..."),
            )
        ),
    ])
    root_names = pdf.Root["/Names"]
    root_names["/JavaScript"] = pdf.make_indirect(
        pikepdf.Dictionary(Names=js_names)
    )

    # Add catalog /AF (array of file specs)
    af_array = pikepdf.Array([pdf.make_indirect(filespec)])
    pdf.Root["/AF"] = pdf.make_indirect(af_array)

    # Add a FileAttachment annotation
    file_attach_annot = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name.FileAttachment,
        Rect=pikepdf.Array([100, 100, 200, 200]),
        FS=pdf.make_indirect(filespec),
    )

    # Add a URI link annotation
    uri_action = pikepdf.Dictionary(
        S=pikepdf.Name.URI,
        URI=pikepdf.String("https://example.com"),
    )
    link_annot = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name.Link,
        Rect=pikepdf.Array([300, 300, 400, 400]),
        A=pdf.make_indirect(uri_action),
    )

    # Add an annotation with /AA
    annot_aa = pikepdf.Dictionary(
        Type=pikepdf.Name.Annot,
        Subtype=pikepdf.Name.Text,
        Rect=pikepdf.Array([50, 50, 150, 150]),
        Contents=pikepdf.String("Note"),
        AA=pikepdf.Dictionary(
            E=pikepdf.Dictionary(
                S=pikepdf.Name.JavaScript,
                JS=pikepdf.String("..."),
            )
        ),
    )

    page.obj["/Annots"] = pdf.make_indirect(
        pikepdf.Array([
            pdf.make_indirect(file_attach_annot),
            pdf.make_indirect(link_annot),
            pdf.make_indirect(annot_aa),
        ])
    )

    # Save to a temporary file
    source_path = tmp_path / "source.pdf"
    pdf.save(source_path)
    pdf.close()

    # Compute original bytes
    original_data = source_path.read_bytes()

    # Output path
    output_path = tmp_path / "output.pdf"

    # Call sanitize_copy
    result = sanitize_copy({
        "path": str(source_path),
        "output_path": str(output_path),
    })

    # Assertions
    assert result["output_path"] == str(output_path)
    assert result["optional_content"] is False
    removed = result["removed"]
    assert removed["info"] == 2
    assert removed["metadata"] == 1
    assert removed["open_action"] == 1
    assert removed["catalog_aa"] == 1
    assert removed["page_aa"] == 1
    assert removed["annot_aa"] == 1
    assert removed["names_js"] == 1
    assert removed["names_embedded"] == 1
    assert removed["catalog_af"] == 1
    assert removed["file_attachment"] == 1
    assert removed["action_removed"] == 1  # URI action removed from link

    # Verify output PDF
    out_pdf = pikepdf.open(output_path)
    assert len(out_pdf.pages) == 1
    # Check docinfo empty
    assert len(out_pdf.docinfo) == 0
    # Check no metadata
    assert "/Metadata" not in out_pdf.Root
    assert "/OpenAction" not in out_pdf.Root
    assert "/AA" not in out_pdf.Root
    out_page = out_pdf.pages[0].obj
    assert "/AA" not in out_page
    annots = out_page.get("/Annots", [])
    # Should have 2 annotations (link and text), file attachment removed
    assert len(annots) == 2
    for annot in annots:
        assert "/A" not in annot
        assert "/AA" not in annot
        assert annot.get("/Subtype") != pikepdf.Name.FileAttachment
    # Check /Names
    names = out_pdf.Root.get("/Names")
    if names is not None:
        assert "/JavaScript" not in names
        assert "/EmbeddedFiles" not in names
    assert "/AF" not in out_pdf.Root
    out_pdf.close()

    # Verify source unchanged
    assert source_path.read_bytes() == original_data

    # Test refusal on existing output
    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({
            "path": str(source_path),
            "output_path": str(output_path),
        })
    assert "exists" in str(exc_info.value).lower()

    # Test refusal on encrypted PDF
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
            "output_path": str(tmp_path / "out2.pdf"),
        })
    assert "encrypted" in str(exc_info.value).lower()

    # Test refusal on signed PDF (with /Perms)
    signed_path = tmp_path / "signed.pdf"
    spdf = pikepdf.Pdf.new()
    spdf.add_blank_page(page_size=(612, 792))
    spdf.Root["/Perms"] = spdf.make_indirect(pikepdf.Dictionary())
    spdf.save(signed_path)
    spdf.close()
    with pytest.raises(SanitizeRefusal) as exc_info:
        sanitize_copy({
            "path": str(signed_path),
            "output_path": str(tmp_path / "out3.pdf"),
        })
    assert "signed" in str(exc_info.value).lower()

    # Test refusal on AcroForm /SigFlags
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
            "output_path": str(tmp_path / "out4.pdf"),
        })
    assert "signed" in str(exc_info.value).lower()
