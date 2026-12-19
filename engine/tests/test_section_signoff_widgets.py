"""Signed pages with interactive AcroForm widgets are re-proven on reopen (SO-5).

Every ordinary binder here is written by export_binder (the app's Save),
changed externally or via resave, and read back through open_binder. No changed
page ID is injected.
"""
from __future__ import annotations

import json
from pathlib import Path
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from pypdf import PdfReader
import pytest
from PIL import Image, ImageChops

from workpaper_engine import session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.cli import handle

A = "a" * 64
IDS = ["pg_1", "pg_2", "pg_3", "pg_4"]


def _pages(*ids: str) -> list[dict]:
    return [{"id": pid, "fingerprint": A, "sourceIndex": IDS.index(pid)} for pid in ids]


def _record(record_id: str, role: str, ids: list[str], **extra) -> dict:
    return {
        "id": record_id,
        "role": role,
        "initials": "PR" if role == "preparer" else "RV",
        "date": "2026-12-15",
        "at": "2026-12-15T17:00:00.000Z",
        "actor": "human",
        "title": "Section",
        "pages": _pages(*ids),
        **extra,
    }


def _session(signoffs=None) -> dict:
    # No tapes: none of these pages is linked to a footing.
    return {
        "formatVersion": 15,
        "seq": 7,
        "sources": [],
        "marks": [],
        "footingExceptions": [],
        "pages": [{"id": pid, "source": "src", "index": i, "rotate": 0} for i, pid in enumerate(IDS)],
        "sectionSignoffs": signoffs if signoffs is not None else [
            _record("so_5", "preparer", ["pg_1", "pg_2"]),
            _record("so_6", "reviewer", ["pg_1", "pg_2"]),
            _record("so_7", "preparer", ["pg_3"]),
        ],
    }


def _source_with_acroform(
    tmp_path: Path,
    *,
    name: str = "source.pdf",
    amount_value: str = "8,175.00",
    checked: bool = False,
    include_unsigned_widgets: bool = False,
    include_page_two_widgets: bool = True,
) -> Path:
    """Four-page fixture matching test_section_signoff_evidence.py plus ReportLab AcroForm."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    logo = tmp_path / "logo.png"
    if not logo.exists():
        Image.new("RGB", (100, 50), (210, 25, 25)).save(logo)
    path = tmp_path / name
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    pages = (
        ("Cash lead", "1,250.00", False),
        ("Cash detail", "8,175.00", True),
        ("Schedule", "400.00", False),
        ("Unsigned memo", "75.00", False),
    )
    for idx, (label, amount, has_image) in enumerate(pages):
        canvas.setFont("Helvetica", 15)
        canvas.drawString(40, 330, label)
        canvas.drawString(360, 330, amount)
        if has_image:
            canvas.drawImage(ImageReader(logo), 40, 120, width=100, height=50)
        if idx == 1 and include_page_two_widgets:
            canvas.acroForm.textfield(
                name="SignedAmount",
                tooltip="Signed Amount",
                x=320,
                y=250,
                width=140,
                height=26,
                value=amount_value,
                maxlen=40,
                borderStyle="solid",
                forceBorder=True,
            )
            canvas.acroForm.checkbox(
                name="SignedConfirmed",
                tooltip="Signed Confirmed",
                x=320,
                y=200,
                buttonStyle="check",
                checked=checked,
                forceBorder=True,
            )
        if idx == 3 and include_unsigned_widgets:
            canvas.acroForm.textfield(
                name="UnsignedNote",
                tooltip="Unsigned Note",
                x=320,
                y=250,
                width=140,
                height=26,
                value="75.00",
                maxlen=40,
                borderStyle="solid",
                forceBorder=True,
            )
            canvas.acroForm.checkbox(
                name="UnsignedFlag",
                tooltip="Unsigned Flag",
                x=320,
                y=200,
                buttonStyle="check",
                checked=False,
                forceBorder=True,
            )
        canvas.showPage()
    canvas.save()
    return path


def _save(source: Path, output: Path, session: dict, key: str = "src", annotations=None) -> None:
    export_binder({
        "sources": {key: str(source)},
        "pages": [{"id": pid, "source": key, "index": i} for i, pid in enumerate(IDS)],
        "annotations": [] if annotations is None else annotations,
        "bookmarks": [],
        "session": session,
        "output": str(output),
    })


def _resave(binder: Path, output: Path, session: dict, annotations=None) -> None:
    """The app's second Save: a de-marked working copy is the only source."""
    working = output.with_name(f"{output.stem}-working.pdf")
    assert handle({"cmd": "clean_copy", "path": str(binder), "output": str(working)})["ok"] is True
    _save(working, output, session, key="binder", annotations=annotations)


def _open(path: Path) -> dict:
    result = handle({"cmd": "open_binder", "path": str(path)})
    assert result["ok"] is True, result
    binder = result["binder"]
    assert binder["found"] and binder["payload_intact"] and binder["geometry_matches"]
    return binder


def _envelope(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        return json.loads(session_store._read_catalog_attachment(pdf))


def _rewrite_envelope(path: Path, output: Path, change) -> None:
    with pikepdf.open(path) as pdf:
        envelope = json.loads(session_store._read_catalog_attachment(pdf))
        change(envelope)
        session_store.strip_embedded_session(pdf)
        raw = json.dumps(envelope).encode("utf-8")
        pdf.attachments[session_store.PAYLOAD_NAME] = session_store._new_spec(pdf, raw)
        session_store._append_af(pdf, pdf.Root, pdf.attachments[session_store.PAYLOAD_NAME].obj)
        session_store._append_af(pdf, pdf.pages[0].obj, session_store._new_spec(pdf, raw).obj)
        pdf.save(output)


def _find_widget(pdf: pikepdf.Pdf, page_index: int, field_name: str) -> pikepdf.Dictionary:
    for annot in pdf.pages[page_index].obj.get(Name("/Annots"), []):
        if annot.get(Name("/Subtype")) == Name("/Widget") and str(annot.get(Name("/T"), "")) == field_name:
            return annot
    raise AssertionError(f"widget {field_name!r} not found on page {page_index}")


def _render(path: Path, page_index: int, *, draw_forms: bool) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        if draw_forms:
            document.init_forms()
        page = document[page_index]
        try:
            bitmap = page.render(
                scale=1,
                draw_annots=draw_forms,
                may_draw_forms=draw_forms,
                fill_color=(255, 255, 255, 255),
            )
            try:
                return bitmap.to_pil().convert("RGB").copy()
            finally:
                bitmap.close()
        finally:
            page.close()


def _page_text(path: Path, page_index: int) -> str:
    with pdfium.PdfDocument(path) as document:
        page = document[page_index]
        text = page.get_textpage()
        try:
            return text.get_text_bounded()
        finally:
            text.close()
            page.close()


def _replace_page_image_pixels(
    path: Path, page_index: int, color: tuple[int, int, int], output: Path
) -> None:
    with pikepdf.open(path) as pdf:
        xobjects = pdf.pages[page_index].obj[Name("/Resources")][Name("/XObject")]
        image_names = [
            name for name, obj in xobjects.items()
            if isinstance(obj, pikepdf.Stream) and obj.get(Name("/Subtype")) == Name("/Image")
        ]
        assert len(image_names) == 1
        image_name = image_names[0]
        original = xobjects[image_name]
        width, height = int(original[Name("/Width")]), int(original[Name("/Height")])
        replacement = pdf.make_stream(bytes(color) * (width * height))
        replacement[Name("/Type")] = Name("/XObject")
        replacement[Name("/Subtype")] = Name("/Image")
        replacement[Name("/Width")] = width
        replacement[Name("/Height")] = height
        replacement[Name("/ColorSpace")] = Name("/DeviceRGB")
        replacement[Name("/BitsPerComponent")] = 8
        xobjects[image_name] = replacement
        pdf.save(output)


def test_unchanged_fresh_save_reopen_resave_and_no_raw_values_stored(tmp_path):
    sentinel = "SECRET-8175.00"
    source = _source_with_acroform(tmp_path, amount_value=sentinel, include_unsigned_widgets=True)
    first, second = tmp_path / "binder.pdf", tmp_path / "binder-2.pdf"
    state = _session()
    _save(source, first, state)

    with pikepdf.open(first) as pdf:
        doc_raw = session_store._read_catalog_attachment(pdf).decode("utf-8")
        page_raw = session_store._read_page_attachment(pdf).decode("utf-8")
    for raw in (doc_raw, page_raw):
        assert sentinel not in raw
        assert "SignedAmount" not in raw
        assert "SignedConfirmed" not in raw
        assert "UnsignedNote" not in raw

    envelope = json.loads(doc_raw)
    assert envelope[session_store.EVIDENCE_SIGNED_KEY] is True
    assert set(envelope[session_store.EVIDENCE_SIGNED_WIDGET_KEY]) == {"pg_1", "pg_2", "pg_3"}
    assert all(
        session_store._is_sha256_hex(digest)
        for digest in envelope[session_store.EVIDENCE_SIGNED_WIDGET_KEY].values()
    )

    opened = _open(first)
    assert opened["changed_evidence_page_ids"] == []
    assert opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"] == state

    # An ordinary resave from the reopened binder keeps digests identical and reopens clean.
    _resave(first, second, opened["session"])
    assert (
        _envelope(second)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]
        == envelope[session_store.EVIDENCE_SIGNED_WIDGET_KEY]
    )
    again = _open(second)
    assert again["changed_evidence_page_ids"] == []
    assert again["session"] == state

    # A source relying on /NeedAppearances also saves and reopens unchanged via export_binder.
    need_ap_src = _source_with_acroform(tmp_path, name="need-ap-src.pdf", include_page_two_widgets=False)
    with pikepdf.open(need_ap_src) as pdf:
        font = pdf.make_indirect(Dictionary(
            Type=Name("/Font"), Subtype=Name("/Type1"),
            BaseFont=Name("/Helvetica"), Encoding=Name("/WinAnsiEncoding"),
        ))
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            FT=Name("/Tx"), T=String("GeneratedField"),
            V=String("555.00"), DA=String("/Helv 12 Tf 0 0 0 rg"),
            Rect=Array([320, 250, 460, 276]), F=4,
        ))
        pdf.pages[1].obj[Name("/Annots")] = Array([widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(
            Fields=Array([widget]),
            NeedAppearances=True,
            DR=Dictionary(Font=Dictionary(Helv=font)),
            DA=String("/Helv 12 Tf 0 0 0 rg"),
        )
        need_ap_ready = tmp_path / "need-ap-ready.pdf"
        pdf.save(need_ap_ready)
    need_ap_binder = tmp_path / "need-ap-binder.pdf"
    _save(need_ap_ready, need_ap_binder, state)
    assert _open(need_ap_binder)["changed_evidence_page_ids"] == []


def test_so5_repro_changing_text_widget_value_and_appearance_on_signed_page_two(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder, tampered, resaved = (
        tmp_path / "binder.pdf", tmp_path / "tampered.pdf", tmp_path / "resaved.pdf"
    )
    state = _session()
    _save(source, binder, state)

    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/V")] = String("9,999.00")
        ap_n = widget[Name("/AP")][Name("/N")]
        raw = ap_n.read_bytes()
        assert b"(8,175.00)" in raw
        ap_n.write(raw.replace(b"(8,175.00)", b"(9,999.00)"))
        pdf.save(tampered)

    # Printed page text, geometry, and content-only visual render stay identical,
    # while form-rendered output visibly changed.
    assert _page_text(binder, 1) == _page_text(tampered, 1)
    with pikepdf.open(binder) as before_pdf, pikepdf.open(tampered) as after_pdf:
        assert (
            session_store.page_geometry_fingerprint(before_pdf)
            == session_store.page_geometry_fingerprint(after_pdf)
        )
    assert _render(binder, 1, draw_forms=False).tobytes() == _render(tampered, 1, draw_forms=False).tobytes()
    assert ImageChops.difference(
        _render(binder, 1, draw_forms=True), _render(tampered, 1, draw_forms=True)
    ).getbbox() is not None

    opened = _open(tampered)
    assert opened["changed_evidence_page_ids"] == ["pg_2"]
    assert opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"] == state

    # An ordinary resave re-anchors the updated widget state.
    _resave(tampered, resaved, opened["session"])
    assert _open(resaved)["changed_evidence_page_ids"] == []


def test_text_widget_value_only_and_appearance_only_changes_are_reported(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    # Value-only change (/AP /N untouched).
    val_only = tmp_path / "value-only.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/V")] = String("9,999.00")
        pdf.save(val_only)
    opened_val = _open(val_only)
    assert opened_val["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_val["changed_linked_evidence_page_ids"] == []
    assert opened_val["session"] == state

    # Appearance-only change (/V untouched, /AP /N stream bytes changed).
    ap_only = tmp_path / "ap-only.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        ap_n = widget[Name("/AP")][Name("/N")]
        ap_n.write(ap_n.read_bytes().replace(b"(8,175.00)", b"(9,999.00)"))
        pdf.save(ap_only)
    opened_ap = _open(ap_only)
    assert opened_ap["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_ap["changed_linked_evidence_page_ids"] == []
    assert opened_ap["session"] == state

    # Geometry-only (/Rect), flag-only (/F hidden), removed /AP, and /NeedAppearances flip.
    rect_only = tmp_path / "rect-only.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/Rect")] = Array([300, 250, 440, 276])
        pdf.save(rect_only)
    assert _open(rect_only)["changed_evidence_page_ids"] == ["pg_2"]

    hidden_only = tmp_path / "hidden-only.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/F")] = 2  # Hidden
        pdf.save(hidden_only)
    assert _open(hidden_only)["changed_evidence_page_ids"] == ["pg_2"]

    dropped_ap = tmp_path / "dropped-ap.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        del widget[Name("/AP")]
        pdf.save(dropped_ap)
    assert _open(dropped_ap)["changed_evidence_page_ids"] == ["pg_2"]

    need_ap_flip = tmp_path / "need-ap-flip.pdf"
    with pikepdf.open(binder) as pdf:
        pdf.Root[Name("/AcroForm")][Name("/NeedAppearances")] = True
        pdf.save(need_ap_flip)
    assert _open(need_ap_flip)["changed_evidence_page_ids"] == ["pg_2"]


def test_added_and_removed_form_widgets_and_values_on_signed_pages(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    # Add a brand-new widget onto signed page one (which originally had no widgets).
    added_pg1 = tmp_path / "added-pg1.pdf"
    with pikepdf.open(binder) as pdf:
        new_widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            FT=Name("/Tx"), T=String("OverlayAmount"),
            V=String("99,999.00"), Rect=Array([350, 320, 450, 345]), F=4,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([new_widget])
        pdf.Root[Name("/AcroForm")][Name("/Fields")].append(new_widget)
        pdf.save(added_pg1)
    assert _open(added_pg1)["changed_evidence_page_ids"] == ["pg_1"]

    # Remove widget from signed page two (from both /Annots and /AcroForm /Fields).
    removed_pg2 = tmp_path / "removed-pg2.pdf"
    with pikepdf.open(binder) as pdf:
        target = _find_widget(pdf, 1, "SignedAmount")
        target_og = target.objgen
        pdf.pages[1].obj[Name("/Annots")] = Array([
            a for a in pdf.pages[1].obj[Name("/Annots")] if a.objgen != target_og
        ])
        pdf.Root[Name("/AcroForm")][Name("/Fields")] = Array([
            f for f in pdf.Root[Name("/AcroForm")][Name("/Fields")] if f.objgen != target_og
        ])
        pdf.save(removed_pg2)
    assert _open(removed_pg2)["changed_evidence_page_ids"] == ["pg_2"]

    # Remove /V (value removed) from signed page two's text widget.
    removed_val = tmp_path / "removed-val.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        del widget[Name("/V")]
        pdf.save(removed_val)
    assert _open(removed_val)["changed_evidence_page_ids"] == ["pg_2"]

    # Add /V to a previously blank text widget on signed page two.
    blank_src = _source_with_acroform(tmp_path, name="blank-src.pdf", amount_value="")
    blank_binder, added_val = tmp_path / "blank-binder.pdf", tmp_path / "added-val.pdf"
    _save(blank_src, blank_binder, state)
    assert _open(blank_binder)["changed_evidence_page_ids"] == []
    with pikepdf.open(blank_binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/V")] = String("1,000.00")
        pdf.save(added_val)
    assert _open(added_val)["changed_evidence_page_ids"] == ["pg_2"]


def test_checkbox_state_value_only_as_only_and_appearance_stream_changes(tmp_path):
    source = _source_with_acroform(tmp_path, checked=False)
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)
    assert _open(binder)["changed_evidence_page_ids"] == []

    # Toggle both /V and /AS from /Off to /Yes.
    both = tmp_path / "cb-both.pdf"
    with pikepdf.open(binder) as pdf:
        cb = _find_widget(pdf, 1, "SignedConfirmed")
        cb[Name("/V")] = Name("/Yes")
        cb[Name("/AS")] = Name("/Yes")
        pdf.save(both)
    assert _open(both)["changed_evidence_page_ids"] == ["pg_2"]

    # Value-only (/V changed, /AS stays /Off).
    val_only = tmp_path / "cb-val-only.pdf"
    with pikepdf.open(binder) as pdf:
        cb = _find_widget(pdf, 1, "SignedConfirmed")
        cb[Name("/V")] = Name("/Yes")
        pdf.save(val_only)
    assert _open(val_only)["changed_evidence_page_ids"] == ["pg_2"]

    # Appearance-state-only (/AS changed, /V stays /Off).
    as_only = tmp_path / "cb-as-only.pdf"
    with pikepdf.open(binder) as pdf:
        cb = _find_widget(pdf, 1, "SignedConfirmed")
        cb[Name("/AS")] = Name("/Yes")
        pdf.save(as_only)
    assert _open(as_only)["changed_evidence_page_ids"] == ["pg_2"]

    # Appearance-stream-only (/V and /AS stay /Off, but /AP /N /Off stream is replaced with /Yes).
    ap_only = tmp_path / "cb-ap-only.pdf"
    with pikepdf.open(binder) as pdf:
        cb = _find_widget(pdf, 1, "SignedConfirmed")
        normal = cb[Name("/AP")][Name("/N")]
        yes_bytes = normal[Name("/Yes")].read_bytes()
        assert yes_bytes != normal[Name("/Off")].read_bytes()
        normal[Name("/Off")].write(yes_bytes)
        pdf.save(ap_only)
    assert _open(ap_only)["changed_evidence_page_ids"] == ["pg_2"]


def test_inherited_field_values_multi_level_checkbox_and_kids_only_parent(tmp_path):
    base = _source_with_acroform(tmp_path, name="base.pdf", include_page_two_widgets=False)
    inherited_src = tmp_path / "inherited-src.pdf"
    with pikepdf.open(base) as pdf:
        font = pdf.make_indirect(Dictionary(
            Type=Name("/Font"), Subtype=Name("/Type1"),
            BaseFont=Name("/Helvetica"), Encoding=Name("/WinAnsiEncoding"),
        ))
        tx_ap = pdf.make_stream(
            b"/Tx BMC q 1 1 118 24 re W n BT /Helv 12 Tf 0 0 0 rg 4 8 Td (8,175.00) Tj ET Q EMC"
        )
        tx_ap[Name("/Type")] = Name("/XObject")
        tx_ap[Name("/Subtype")] = Name("/Form")
        tx_ap[Name("/FormType")] = 1
        tx_ap[Name("/BBox")] = Array([0, 0, 120, 26])
        tx_ap[Name("/Resources")] = Dictionary(Font=Dictionary(Helv=font))

        grandparent = pdf.make_indirect(Dictionary(
            T=String("Section"),
            FT=Name("/Tx"),
            V=String("8,175.00"),
            DA=String("/Helv 12 Tf 0 0 0 rg"),
        ))
        parent = pdf.make_indirect(Dictionary(
            T=String("Line1"),
            Parent=grandparent,
        ))
        tx_widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([320, 250, 440, 276]), F=4,
            Parent=parent, AP=Dictionary(N=tx_ap),
        ))
        parent[Name("/Kids")] = Array([tx_widget])
        grandparent[Name("/Kids")] = Array([parent])

        # Inherited button/checkbox state on parent field.
        cb_yes = pdf.make_stream(b"q 0 0 0 RG 2 w 2 8 m 7 2 l 14 14 l S Q")
        cb_yes[Name("/Type")] = Name("/XObject")
        cb_yes[Name("/Subtype")] = Name("/Form")
        cb_yes[Name("/FormType")] = 1
        cb_yes[Name("/BBox")] = Array([0, 0, 16, 16])
        cb_off = pdf.make_stream(b"q 0 0 0 RG 1 w 1 1 14 14 re S Q")
        cb_off[Name("/Type")] = Name("/XObject")
        cb_off[Name("/Subtype")] = Name("/Form")
        cb_off[Name("/FormType")] = 1
        cb_off[Name("/BBox")] = Array([0, 0, 16, 16])

        cb_parent = pdf.make_indirect(Dictionary(
            T=String("ApprovalGroup"),
            FT=Name("/Btn"),
            V=Name("/Off"),
        ))
        cb_widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([320, 200, 336, 216]), F=4,
            Parent=cb_parent, AS=Name("/Off"),
            AP=Dictionary(N=Dictionary(Yes=cb_yes, Off=cb_off)),
        ))
        cb_parent[Name("/Kids")] = Array([cb_widget])

        pdf.pages[1].obj[Name("/Annots")] = Array([tx_widget, cb_widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(
            Fields=Array([grandparent, cb_parent]),
            DR=Dictionary(Font=Dictionary(Helv=font)),
            DA=String("/Helv 12 Tf 0 0 0 rg"),
        )
        pdf.save(inherited_src)

    binder, resaved = tmp_path / "inherited-binder.pdf", tmp_path / "inherited-resaved.pdf"
    state = _session()
    _save(inherited_src, binder, state)
    assert _open(binder)["changed_evidence_page_ids"] == []
    _resave(binder, resaved, state)
    assert _open(resaved)["changed_evidence_page_ids"] == []

    def find_root_field(pdf: pikepdf.Pdf, name: str) -> pikepdf.Dictionary:
        for field in pdf.Root[Name("/AcroForm")][Name("/Fields")]:
            if str(field.get(Name("/T"), "")) == name:
                return field
        raise AssertionError(f"root field {name!r} not found")

    # Mutate ONLY the grandparent's inherited /V (child widget and /AP untouched).
    gp_changed = tmp_path / "gp-changed.pdf"
    with pikepdf.open(binder) as pdf:
        section = find_root_field(pdf, "Section")
        leaf = section[Name("/Kids")][0][Name("/Kids")][0]
        assert Name("/V") not in leaf
        section[Name("/V")] = String("9,999.00")
        pdf.save(gp_changed)
    assert _open(gp_changed)["changed_evidence_page_ids"] == ["pg_2"]

    # Override /V on intermediate parent field only.
    parent_override = tmp_path / "parent-override.pdf"
    with pikepdf.open(binder) as pdf:
        parent_node = find_root_field(pdf, "Section")[Name("/Kids")][0]
        parent_node[Name("/V")] = String("7,777.00")
        pdf.save(parent_override)
    assert _open(parent_override)["changed_evidence_page_ids"] == ["pg_2"]

    # Mutate ONLY the parent checkbox's inherited /V (child /AS untouched).
    cb_parent_changed = tmp_path / "cb-parent-changed.pdf"
    with pikepdf.open(binder) as pdf:
        find_root_field(pdf, "ApprovalGroup")[Name("/V")] = Name("/Yes")
        pdf.save(cb_parent_changed)
    assert _open(cb_parent_changed)["changed_evidence_page_ids"] == ["pg_2"]

    # Child widget omitting /Parent (linked ONLY through /AcroForm /Fields -> /Kids).
    kids_only_binder = tmp_path / "kids-only-binder.pdf"
    kids_only_changed = tmp_path / "kids-only-changed.pdf"
    with pikepdf.open(base) as pdf:
        child = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([320, 250, 440, 276]), F=4,
        ))
        parent_only = pdf.make_indirect(Dictionary(
            T=String("KidsOnly"), FT=Name("/Tx"), V=String("100.00"),
            Kids=Array([child]),
        ))
        pdf.pages[1].obj[Name("/Annots")] = Array([child])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent_only]))
        session_store.embed_session(pdf, state)
        pdf.save(kids_only_binder)
    assert _open(kids_only_binder)["changed_evidence_page_ids"] == []
    with pikepdf.open(kids_only_binder) as pdf:
        pdf.Root[Name("/AcroForm")][Name("/Fields")][0][Name("/V")] = String("200.00")
        pdf.save(kids_only_changed)
    assert _open(kids_only_changed)["changed_evidence_page_ids"] == ["pg_2"]


def test_unrelated_unsigned_page_and_unsigned_session_unchanged(tmp_path):
    source = _source_with_acroform(tmp_path, include_unsigned_widgets=True)
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    # Edit text widget value + appearance and toggle checkbox on unsigned page four (pg_4).
    unsigned_edited = tmp_path / "unsigned-edited.pdf"
    with pikepdf.open(binder) as pdf:
        note = _find_widget(pdf, 3, "UnsignedNote")
        note[Name("/V")] = String("999.00")
        ap_n = note[Name("/AP")][Name("/N")]
        ap_n.write(ap_n.read_bytes().replace(b"(75.00)", b"(999.00)"))
        flag = _find_widget(pdf, 3, "UnsignedFlag")
        flag[Name("/V")] = Name("/Yes")
        flag[Name("/AS")] = Name("/Yes")
        pdf.save(unsigned_edited)
    assert _open(unsigned_edited)["changed_evidence_page_ids"] == []

    # Add a widget onto unsigned page four.
    unsigned_added = tmp_path / "unsigned-added.pdf"
    with pikepdf.open(binder) as pdf:
        extra = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            FT=Name("/Tx"), T=String("ExtraUnsigned"),
            V=String("42.00"), Rect=Array([40, 40, 140, 66]), F=4,
        ))
        pdf.pages[3].obj[Name("/Annots")].append(extra)
        pdf.Root[Name("/AcroForm")][Name("/Fields")].append(extra)
        pdf.save(unsigned_added)
    assert _open(unsigned_added)["changed_evidence_page_ids"] == []

    # Remove all widgets from unsigned page four.
    unsigned_removed = tmp_path / "unsigned-removed.pdf"
    with pikepdf.open(binder) as pdf:
        pg4_ogs = {a.objgen for a in pdf.pages[3].obj[Name("/Annots")]}
        del pdf.pages[3].obj[Name("/Annots")]
        pdf.Root[Name("/AcroForm")][Name("/Fields")] = Array([
            f for f in pdf.Root[Name("/AcroForm")][Name("/Fields")] if f.objgen not in pg4_ogs
        ])
        pdf.save(unsigned_removed)
    assert _open(unsigned_removed)["changed_evidence_page_ids"] == []

    # Unsigned session emits no signed widget key and keeps existing behavior unchanged.
    unsigned_plain = tmp_path / "unsigned-plain.pdf"
    plain_state = {
        "formatVersion": 14, "seq": 1, "sources": [], "marks": [], "footingExceptions": [],
        "pages": [{"id": pid, "source": "src", "index": i, "rotate": 0} for i, pid in enumerate(IDS)],
    }
    _save(source, unsigned_plain, plain_state)
    plain_env = _envelope(unsigned_plain)
    assert session_store.EVIDENCE_SIGNED_KEY not in plain_env
    assert session_store.EVIDENCE_SIGNED_VISUAL_KEY not in plain_env
    assert session_store.EVIDENCE_SIGNED_WIDGET_KEY not in plain_env


def test_ordinary_editable_workpaper_annotations_and_signoff_history_stay_separate(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    annotated_source = tmp_path / "annotated-source.pdf"
    with pikepdf.open(source) as pdf:
        pdf.pages[1].obj[Name("/Annots")].append(pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([200, 100, 220, 120]),
            Contents=String("Client memo"), NM=String("client-note-1"),
        )))
        pdf.save(annotated_source)

    signoffs = [
        _record("so_5", "preparer", ["pg_1", "pg_2"]),
        _record("so_6", "reviewer", ["pg_1", "pg_2"]),
        _record("so_7", "preparer", ["pg_1", "pg_2"], supersedes=["so_5"]),
        {
            **_record("so_8", "preparer", ["pg_3"]),
            "pages": [{"id": "pg_9", "fingerprint": A, "sourceIndex": 9}],
        },
    ]
    state = _session(signoffs)
    annotations = [
        {"kind": "tick", "page": "pg_1", "nx": 0.75, "ny": 0.25, "author": "PR"},
        {"kind": "note", "page": "pg_2", "nx": 0.2, "ny": 0.3, "note": "Checked form", "author": "RV"},
    ]
    first, annot_edited, second, tampered = (
        tmp_path / "annot-first.pdf",
        tmp_path / "annot-edited.pdf",
        tmp_path / "annot-second.pdf",
        tmp_path / "annot-tampered.pdf",
    )
    _save(annotated_source, first, state, annotations=annotations)
    first_widget_digests = _envelope(first)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]
    assert set(first_widget_digests) == {"pg_1", "pg_2"}

    # Directly adding/modifying ordinary non-widget annotations on signed pg_2
    # must NOT falsely trigger widget evidence change.
    with pikepdf.open(first) as pdf:
        pdf.pages[1].obj[Name("/Annots")].append(pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([150, 100, 170, 120]),
            Contents=String("Extra reviewer comment"), NM=String("client-note-2"),
        )))
        pdf.save(annot_edited)
    assert _open(annot_edited)["changed_evidence_page_ids"] == []

    # Resaving with additional LedgerPDF editable marks preserves widget digests & client notes.
    more_annotations = annotations + [
        {"kind": "cross", "page": "pg_2", "nx": 0.5, "ny": 0.4, "author": "RV"},
    ]
    _resave(first, second, state, annotations=more_annotations)
    assert _envelope(second)[session_store.EVIDENCE_SIGNED_WIDGET_KEY] == first_widget_digests
    reopened = _open(second)
    assert reopened["changed_evidence_page_ids"] == []
    assert reopened["session"] == state

    # Tampering with the widget on pg_2 flags pg_2 while preserving annotations and sign-off history.
    with pikepdf.open(second) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/V")] = String("1,000.00")
        pdf.save(tampered)
    with pikepdf.open(tampered) as pdf:
        wpt_count = sum(
            1 for page in pdf.pages for annot in page.obj.get(Name("/Annots"), [])
            if session_store.WPT_DATA in annot
        )
        client_notes = [
            str(annot.get(Name("/NM"), ""))
            for annot in pdf.pages[1].obj.get(Name("/Annots"), [])
            if annot.get(Name("/Subtype")) == Name("/Text")
            and session_store.WPT_DATA not in annot
        ]
    assert wpt_count == 3
    assert client_notes == ["client-note-1"]
    after_tamper = _open(tampered)
    assert after_tamper["changed_evidence_page_ids"] == ["pg_2"]
    assert after_tamper["session"] == state


def test_old_sessions_compatibility_migration_and_no_silent_weakening(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    # Simulate a pre-SO-5 signed binder (has text + visual evidence, lacks widget evidence key).
    prior = tmp_path / "prior-pre-so5.pdf"
    _rewrite_envelope(
        binder, prior, lambda env: env.pop(session_store.EVIDENCE_SIGNED_WIDGET_KEY)
    )
    opened_prior = _open(prior)
    assert opened_prior["changed_evidence_page_ids"] == []
    assert opened_prior["session"] == state

    # Existing text and visual proofs remain fully enforced on old sessions (no silent weakening).
    prior_text_changed = tmp_path / "prior-text-changed.pdf"
    with pikepdf.open(prior) as pdf:
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 15 Tf 40 330 Td (Cash lead revised) Tj ET")
        pdf.save(prior_text_changed)
    assert _open(prior_text_changed)["changed_evidence_page_ids"] == ["pg_1"]

    prior_pixel_changed = tmp_path / "prior-pixel-changed.pdf"
    _replace_page_image_pixels(prior, 1, (20, 60, 215), prior_pixel_changed)
    assert _open(prior_pixel_changed)["changed_evidence_page_ids"] == ["pg_2"]

    # Ordinary resave migrates the old binder forward so subsequent widget edits are caught.
    migrated, migrated_tampered = tmp_path / "migrated.pdf", tmp_path / "migrated-tampered.pdf"
    _resave(prior, migrated, opened_prior["session"])
    assert set(_envelope(migrated)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]) == {"pg_1", "pg_2", "pg_3"}
    assert _open(migrated)["changed_evidence_page_ids"] == []
    with pikepdf.open(migrated) as pdf:
        _find_widget(pdf, 1, "SignedAmount")[Name("/V")] = String("9,999.00")
        pdf.save(migrated_tampered)
    assert _open(migrated_tampered)["changed_evidence_page_ids"] == ["pg_2"]

    # When widget evidence key IS present, missing/malformed entries fail closed (no silent weakening).
    missing_one = tmp_path / "missing-widget-one.pdf"
    _rewrite_envelope(
        binder, missing_one,
        lambda env: env[session_store.EVIDENCE_SIGNED_WIDGET_KEY].pop("pg_2"),
    )
    assert _open(missing_one)["changed_evidence_page_ids"] == ["pg_2"]

    bad_digest = tmp_path / "bad-widget-digest.pdf"
    _rewrite_envelope(
        binder, bad_digest,
        lambda env: env[session_store.EVIDENCE_SIGNED_WIDGET_KEY].__setitem__("pg_2", "not-hex"),
    )
    assert _open(bad_digest)["changed_evidence_page_ids"] == ["pg_2"]

    bad_container = tmp_path / "bad-widget-container.pdf"
    _rewrite_envelope(
        binder, bad_container,
        lambda env: env.__setitem__(session_store.EVIDENCE_SIGNED_WIDGET_KEY, None),
    )
    assert _open(bad_container)["changed_evidence_page_ids"] == ["pg_1", "pg_2", "pg_3"]


def test_bounded_processing_and_conservative_unprovable_widget_evidence(tmp_path, monkeypatch):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    # Cyclic /Parent chain on signed page two fails conservatively for pg_2 only.
    cyclic = tmp_path / "cyclic-parent.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        parent_a = pdf.make_indirect(Dictionary(T=String("A")))
        parent_b = pdf.make_indirect(Dictionary(T=String("B"), Parent=parent_a))
        parent_a[Name("/Parent")] = parent_b
        widget[Name("/Parent")] = parent_a
        pdf.save(cyclic)
    opened_cyclic = _open(cyclic)
    assert opened_cyclic["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_cyclic["session"] == state

    # Malformed /AP on signed page two fails conservatively for pg_2 only.
    bad_ap = tmp_path / "bad-ap.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        widget[Name("/AP")] = Dictionary(N=String("not-a-stream"))
        pdf.save(bad_ap)
    opened_bad_ap = _open(bad_ap)
    assert opened_bad_ap["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_bad_ap["session"] == state

    # Oversized FlateDecode /AP stream (> _WIDGET_EVIDENCE_MAX_STREAM_BYTES) on pg_2
    # is bounded during decompression and flags pg_2 only while keeping session intact.
    oversized_stream = tmp_path / "oversized-stream.pdf"
    with pikepdf.open(binder) as pdf:
        widget = _find_widget(pdf, 1, "SignedAmount")
        big = pdf.make_stream(b"%" + b" " * (session_store._WIDGET_EVIDENCE_MAX_STREAM_BYTES + 1024))
        big[Name("/Type")] = Name("/XObject")
        big[Name("/Subtype")] = Name("/Form")
        big[Name("/FormType")] = 1
        big[Name("/BBox")] = Array([0, 0, 140, 26])
        widget[Name("/AP")] = Dictionary(N=big)
        pdf.save(oversized_stream)
    opened_big = _open(oversized_stream)
    assert opened_big["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_big["session"] == state

    # Dynamic /XFA on /AcroForm cannot be statically proven -> flags all signed pages conservatively.
    xfa = tmp_path / "xfa.pdf"
    with pikepdf.open(binder) as pdf:
        pdf.Root[Name("/AcroForm")][Name("/XFA")] = String("dynamic")
        pdf.save(xfa)
    opened_xfa = _open(xfa)
    assert opened_xfa["changed_evidence_page_ids"] == ["pg_1", "pg_2", "pg_3"]
    assert opened_xfa["session"] == state

    # Save-time bound exceeded on pg_2 (> _WIDGET_EVIDENCE_MAX_PAGE_WIDGETS) still saves,
    # proves pg_1 and pg_3, and flags only pg_2 on reopen.
    bounded_save = tmp_path / "bounded-save.pdf"
    monkeypatch.setattr(session_store, "_WIDGET_EVIDENCE_MAX_PAGE_WIDGETS", 1)
    _save(source, bounded_save, state)
    assert set(_envelope(bounded_save)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]) == {"pg_1", "pg_3"}
    opened_bounded = _open(bounded_save)
    assert opened_bounded["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_bounded["session"] == state
    monkeypatch.undo()
    assert _open(bounded_save)["changed_evidence_page_ids"] == ["pg_2"]

    # Reopen-time single-page exception in _page_widget_digest flags only pg_2.
    real_digest = session_store._page_widget_digest

    def fail_page_two(pdf, page_index, **kwargs):
        if page_index == 1:
            raise RuntimeError("simulated widget digest failure")
        return real_digest(pdf, page_index, **kwargs)

    monkeypatch.setattr(session_store, "_page_widget_digest", fail_page_two)
    partial = _open(binder)
    assert partial["changed_evidence_page_ids"] == ["pg_2"]
    assert partial["session"] == state


def test_so5b_clearing_acroform_fields_or_unlinking_kids_flags_signed_page(tmp_path):
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder, resaved = tmp_path / "binder.pdf", tmp_path / "resaved.pdf"
    state = _session()
    _save(source, binder, state)

    fields_before = PdfReader(binder).get_fields() or {}
    assert "SignedAmount" in fields_before
    assert str(fields_before["SignedAmount"].get("/V", "")) == "8,175.00"

    # Honest reopen and resave (with renumbered indirect objects) stay clean and identical.
    first_digests = _envelope(binder)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]
    assert _open(binder)["changed_evidence_page_ids"] == []
    _resave(binder, resaved, state)
    assert _envelope(resaved)[session_store.EVIDENCE_SIGNED_WIDGET_KEY] == first_digests
    assert _open(resaved)["changed_evidence_page_ids"] == []

    # Isolated negative test (SO-5b): clear ONLY /AcroForm /Fields while keeping page 2 /Annots intact.
    cleared_fields = tmp_path / "cleared-fields-only.pdf"
    with pikepdf.open(binder) as pdf:
        pdf.Root[Name("/AcroForm")][Name("/Fields")] = Array([])
        pdf.save(cleared_fields)

    with pikepdf.open(cleared_fields) as pdf:
        intact_widget = _find_widget(pdf, 1, "SignedAmount")
        assert str(intact_widget.get(Name("/V"), "")) == "8,175.00"
    assert "SignedAmount" not in (PdfReader(cleared_fields).get_fields() or {})

    opened_cleared = _open(cleared_fields)
    assert opened_cleared["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_cleared["changed_linked_evidence_page_ids"] == []
    assert opened_cleared["session"] == state

    # Removing only SignedAmount from /AcroForm /Fields while keeping SignedConfirmed and page /Annots intact.
    dropped_one = tmp_path / "dropped-one-field-only.pdf"
    with pikepdf.open(binder) as pdf:
        target_og = _find_widget(pdf, 1, "SignedAmount").objgen
        pdf.Root[Name("/AcroForm")][Name("/Fields")] = Array([
            f for f in pdf.Root[Name("/AcroForm")][Name("/Fields")] if f.objgen != target_og
        ])
        pdf.save(dropped_one)
    assert "SignedAmount" not in (PdfReader(dropped_one).get_fields() or {})
    assert _open(dropped_one)["changed_evidence_page_ids"] == ["pg_2"]

    # Split parent/child widget: unlinking ONLY parent /Kids while leaving /Parent and page /Annots intact.
    base = _source_with_acroform(tmp_path, name="base.pdf", include_page_two_widgets=False)
    split_src = tmp_path / "split-src.pdf"
    with pikepdf.open(base) as pdf:
        parent = pdf.make_indirect(Dictionary(
            T=String("SplitAmount"), FT=Name("/Tx"), V=String("8,175.00"),
        ))
        child = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([320, 250, 460, 276]), F=4, Parent=parent,
        ))
        parent[Name("/Kids")] = Array([child])
        pdf.pages[1].obj[Name("/Annots")] = Array([child])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent]))
        pdf.save(split_src)

    split_binder, split_resaved, unlinked_kids = (
        tmp_path / "split-binder.pdf",
        tmp_path / "split-resaved.pdf",
        tmp_path / "unlinked-kids.pdf",
    )
    _save(split_src, split_binder, state)
    assert _open(split_binder)["changed_evidence_page_ids"] == []
    _resave(split_binder, split_resaved, state)
    assert _open(split_resaved)["changed_evidence_page_ids"] == []

    with pikepdf.open(split_binder) as pdf:
        split_root = pdf.Root[Name("/AcroForm")][Name("/Fields")][0]
        assert str(split_root.get(Name("/T"), "")) == "SplitAmount"
        split_root[Name("/Kids")] = Array([])
        pdf.save(unlinked_kids)
    opened_unlinked = _open(unlinked_kids)
    assert opened_unlinked["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_unlinked["session"] == state


def test_so5c_stream_length_precheck_and_unsupported_filters_fail_conservatively(tmp_path, monkeypatch):
    class _StubStream:
        def __init__(self, meta: dict, raw_bytes: bytes = b""):
            self._meta = meta
            self._raw = raw_bytes
            self.raw_reads = 0
            self.decoded_reads = 0

        def get(self, key, default=None):
            return self._meta.get(key, default)

        def read_raw_bytes(self):
            self.raw_reads += 1
            return self._raw

        def read_bytes(self):
            self.decoded_reads += 1
            raise AssertionError("unbounded read_bytes must never be called")

    # 1. Precheck /Length and /DL BEFORE calling read_raw_bytes.
    over_raw_uncompressed = _StubStream({
        Name("/Length"): session_store._WIDGET_EVIDENCE_MAX_STREAM_BYTES + 1,
    })
    with pytest.raises(session_store._WidgetEvidenceUnprovable):
        session_store._read_widget_stream_bytes(over_raw_uncompressed, {"stream_bytes": 0})
    assert over_raw_uncompressed.raw_reads == 0

    over_raw_flate = _StubStream({
        Name("/Filter"): Name("/FlateDecode"),
        Name("/Length"): session_store._WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES + 1,
    })
    with pytest.raises(session_store._WidgetEvidenceUnprovable):
        session_store._read_widget_stream_bytes(over_raw_flate, {"stream_bytes": 0})
    assert over_raw_flate.raw_reads == 0

    over_dl_flate = _StubStream({
        Name("/Filter"): Name("/FlateDecode"),
        Name("/Length"): 16,
        Name("/DL"): session_store._WIDGET_EVIDENCE_MAX_STREAM_BYTES + 1,
    })
    with pytest.raises(session_store._WidgetEvidenceUnprovable):
        session_store._read_widget_stream_bytes(over_dl_flate, {"stream_bytes": 0})
    assert over_dl_flate.raw_reads == 0

    for bad_len in (-1, True, String("10")):
        bad_len_stream = _StubStream({Name("/Length"): bad_len})
        with pytest.raises(session_store._WidgetEvidenceUnprovable):
            session_store._read_widget_stream_bytes(bad_len_stream, {"stream_bytes": 0})
        assert bad_len_stream.raw_reads == 0

    # 2. Post-read check remains enforced when /Length is absent or understated.
    with monkeypatch.context() as mp:
        mp.setattr(session_store, "_WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES", 32)
        payload = zlib.compress(b"x" * 100 + bytes(range(64)))
        assert len(payload) > 32
        understated_flate = _StubStream(
            {Name("/Filter"): Name("/FlateDecode"), Name("/Length"): 8},
            raw_bytes=payload,
        )
        with pytest.raises(session_store._WidgetEvidenceUnprovable):
            session_store._read_widget_stream_bytes(understated_flate, {"stream_bytes": 0})
        assert understated_flate.raw_reads == 1

        omitted_len_flate = _StubStream(
            {Name("/Filter"): Name("/FlateDecode")},
            raw_bytes=payload,
        )
        with pytest.raises(session_store._WidgetEvidenceUnprovable):
            session_store._read_widget_stream_bytes(omitted_len_flate, {"stream_bytes": 0})
        assert omitted_len_flate.raw_reads == 1

    with monkeypatch.context() as mp:
        mp.setattr(session_store, "_WIDGET_EVIDENCE_MAX_STREAM_BYTES", 16)
        understated_raw = _StubStream({Name("/Length"): 4}, raw_bytes=b"A" * 32)
        with pytest.raises(session_store._WidgetEvidenceUnprovable):
            session_store._read_widget_stream_bytes(understated_raw, {"stream_bytes": 0})
        assert understated_raw.raw_reads == 1

    # 3. Unsupported filters, filter chains, and nontrivial DecodeParms never call read_raw_bytes/read_bytes.
    for meta in (
        {Name("/Filter"): Name("/ASCIIHexDecode"), Name("/Length"): 10},
        {Name("/Filter"): Array([Name("/FlateDecode"), Name("/FlateDecode")]), Name("/Length"): 10},
        {
            Name("/Filter"): Name("/FlateDecode"),
            Name("/DecodeParms"): Dictionary(Predictor=12, Columns=4),
            Name("/Length"): 10,
        },
        {
            Name("/Filter"): Array([Name("/FlateDecode")]),
            Name("/DecodeParms"): Array([Dictionary(Predictor=2, Columns=4)]),
            Name("/Length"): 10,
        },
    ):
        stub = _StubStream(meta, raw_bytes=b"ignored")
        with pytest.raises(session_store._WidgetEvidenceUnprovable):
            session_store._read_widget_stream_bytes(stub, {"stream_bytes": 0})
        assert stub.raw_reads == 0
        assert stub.decoded_reads == 0

    # 3b. Supported ordinary Flate variants decode cleanly in unit tests as well.
    sample_plain = b"q 0 0 0 rg Q"
    sample_flate = zlib.compress(sample_plain)
    for meta in (
        {Name("/Filter"): Name("/FlateDecode"), Name("/Length"): len(sample_flate)},
        {Name("/Filter"): Array([Name("/FlateDecode")]), Name("/Length"): len(sample_flate)},
        {
            Name("/Filter"): Array([Name("/FlateDecode")]),
            Name("/DecodeParms"): Array([None]),
            Name("/Length"): len(sample_flate),
        },
        {
            Name("/Filter"): Name("/FlateDecode"),
            Name("/DecodeParms"): Dictionary(Predictor=1),
            Name("/Length"): len(sample_flate),
        },
    ):
        stub = _StubStream(meta, raw_bytes=sample_flate)
        assert session_store._read_widget_stream_bytes(stub, {"stream_bytes": 0}) == sample_plain
        assert stub.raw_reads == 1
        assert stub.decoded_reads == 0

    # 4. End-to-end PDF verification: unsupported filters and nontrivial DecodeParms mark only pg_2 unprovable.
    source = _source_with_acroform(tmp_path, amount_value="8,175.00")
    binder = tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)
    assert _open(binder)["changed_evidence_page_ids"] == []

    def _save_preserving_filters(pdf, path):
        # The writer otherwise normalizes double Flate and ASCIIHex on save.
        pdf.save(
            path,
            compress_streams=False,
            stream_decode_level=pikepdf.StreamDecodeLevel.none,
        )

    # 4a. Multi-filter chain [/FlateDecode /FlateDecode] fails conservatively on reopen and on save.
    double_flate_reopen = tmp_path / "double-flate-reopen.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        raw_ap = ap_n.read_bytes()
        ap_n.write(
            zlib.compress(zlib.compress(raw_ap)),
            filter=Array([Name("/FlateDecode"), Name("/FlateDecode")]),
        )
        _save_preserving_filters(pdf, double_flate_reopen)
    with pikepdf.open(double_flate_reopen) as pdf:
        saved_filter = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")].get(Name("/Filter"))
        assert [str(f) for f in saved_filter] == ["/FlateDecode", "/FlateDecode"]
    opened_double = _open(double_flate_reopen)
    assert opened_double["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_double["session"] == state

    double_flate_src = tmp_path / "double-flate-src.pdf"
    double_flate_saved = tmp_path / "double-flate-saved.pdf"
    with pikepdf.open(source) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(
            zlib.compress(zlib.compress(ap_n.read_bytes())),
            filter=Array([Name("/FlateDecode"), Name("/FlateDecode")]),
        )
        _save_preserving_filters(pdf, double_flate_src)
    with pikepdf.open(double_flate_src) as pdf:
        src_filter = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")].get(Name("/Filter"))
        assert [str(f) for f in src_filter] == ["/FlateDecode", "/FlateDecode"]
    _save(double_flate_src, double_flate_saved, state)
    assert set(_envelope(double_flate_saved)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]) == {"pg_1", "pg_3"}
    assert _open(double_flate_saved)["changed_evidence_page_ids"] == ["pg_2"]

    # 4b. Unsupported single filter (/ASCIIHexDecode) fails conservatively for pg_2 only.
    ascii_hex = tmp_path / "ascii-hex.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(ap_n.read_bytes().hex().encode("ascii") + b">", filter=Name("/ASCIIHexDecode"))
        _save_preserving_filters(pdf, ascii_hex)
    opened_hex = _open(ascii_hex)
    assert opened_hex["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_hex["session"] == state

    # 4c. Nontrivial /DecodeParms (/Predictor 12) decoding to the EXACT same bytes
    # still fails conservatively on reopen and omits pg_2 on save instead of unbounded read_bytes.
    predictor_pdf = tmp_path / "flate-predictor.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        raw_ap = ap_n.read_bytes()
        ap_n.write(
            zlib.compress(b"\x02" + raw_ap),
            filter=Name("/FlateDecode"),
            decode_parms=Dictionary(Predictor=12, Columns=len(raw_ap)),
        )
        _save_preserving_filters(pdf, predictor_pdf)
    with pikepdf.open(predictor_pdf) as pdf:
        assert _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")].read_bytes() == raw_ap
    opened_pred = _open(predictor_pdf)
    assert opened_pred["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_pred["session"] == state

    predictor_src = tmp_path / "flate-predictor-src.pdf"
    predictor_saved = tmp_path / "flate-predictor-saved.pdf"
    with pikepdf.open(source) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        raw_src_ap = ap_n.read_bytes()
        ap_n.write(
            zlib.compress(b"\x02" + raw_src_ap),
            filter=Name("/FlateDecode"),
            decode_parms=Dictionary(Predictor=12, Columns=len(raw_src_ap)),
        )
        _save_preserving_filters(pdf, predictor_src)
    _save(predictor_src, predictor_saved, state)
    assert set(_envelope(predictor_saved)[session_store.EVIDENCE_SIGNED_WIDGET_KEY]) == {"pg_1", "pg_3"}
    assert _open(predictor_saved)["changed_evidence_page_ids"] == ["pg_2"]

    # 4d. Raw stream limit precheck on a real saved PDF flags pg_2 only.
    with monkeypatch.context() as mp:
        mp.setattr(session_store, "_WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES", 10)
        opened_raw_cap = _open(binder)
        assert opened_raw_cap["changed_evidence_page_ids"] == ["pg_2"]
        assert opened_raw_cap["session"] == state

    # 5. Supported ordinary Flate (/FlateDecode, [/FlateDecode], trivial defaults) and uncompressed stay preserved.
    flate_array = tmp_path / "flate-array.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(zlib.compress(ap_n.read_bytes()), filter=Array([Name("/FlateDecode")]))
        _save_preserving_filters(pdf, flate_array)
    assert _open(flate_array)["changed_evidence_page_ids"] == []

    flate_null_parms = tmp_path / "flate-null-parms.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(
            zlib.compress(ap_n.read_bytes()),
            filter=Array([Name("/FlateDecode")]),
            decode_parms=Array([None]),
        )
        _save_preserving_filters(pdf, flate_null_parms)
    assert _open(flate_null_parms)["changed_evidence_page_ids"] == []

    flate_default_parms = tmp_path / "flate-default-parms.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(
            zlib.compress(ap_n.read_bytes()),
            filter=Name("/FlateDecode"),
            decode_parms=Dictionary(Predictor=1),
        )
        _save_preserving_filters(pdf, flate_default_parms)
    assert _open(flate_default_parms)["changed_evidence_page_ids"] == []

    uncompressed = tmp_path / "uncompressed.pdf"
    with pikepdf.open(binder) as pdf:
        ap_n = _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")]
        ap_n.write(ap_n.read_bytes())
        _save_preserving_filters(pdf, uncompressed)
    with pikepdf.open(uncompressed) as pdf:
        assert _find_widget(pdf, 1, "SignedAmount")[Name("/AP")][Name("/N")].get(Name("/Filter")) is None
    assert _open(uncompressed)["changed_evidence_page_ids"] == []
