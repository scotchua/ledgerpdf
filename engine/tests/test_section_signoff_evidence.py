"""Signed pages without a linked tape are re-proven on reopen through the real engine.

Every binder here is written by export_binder (the app's Save), changed by the
engine's own Edit a copy (text or image) or by another program, and read back
by the same open_binder path the app uses. No changed page ID is injected.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from PIL import Image, ImageChops

from workpaper_engine import session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.cli import handle
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.image_copy import image_copy_apply, image_copy_preview, image_copy_targets

A = "a" * 64
IDS = ["pg_1", "pg_2", "pg_3", "pg_4"]


def _pages(*ids):
    return [{"id": pid, "fingerprint": A, "sourceIndex": IDS.index(pid)} for pid in ids]


def _record(record_id, role, ids, **extra):
    return {"id": record_id, "role": role, "initials": "PR" if role == "preparer" else "RV",
            "date": "2026-12-15", "at": "2026-12-15T17:00:00.000Z", "actor": "human",
            "title": "Section", "pages": _pages(*ids), **extra}


def _session(signoffs=None):
    # No tapes: none of these pages is linked to a footing.
    return {"formatVersion": 15, "seq": 7, "sources": [], "marks": [], "footingExceptions": [],
            "pages": [{"id": pid, "source": "src", "index": i, "rotate": 0} for i, pid in enumerate(IDS)],
            "sectionSignoffs": signoffs if signoffs is not None else [
                _record("so_5", "preparer", ["pg_1", "pg_2"]),
                _record("so_6", "reviewer", ["pg_1", "pg_2"]),
                _record("so_7", "preparer", ["pg_3"]),
            ]}


def _source(tmp_path: Path) -> Path:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    logo = tmp_path / "logo.png"
    Image.new("RGB", (100, 50), (210, 25, 25)).save(logo)
    path = tmp_path / "source.pdf"
    canvas = Canvas(str(path), pagesize=(500, 400), invariant=1)
    for label, amount, image in (("Cash lead", "1,250.00", False), ("Cash detail", "8,175.00", True),
                                 ("Schedule", "400.00", False), ("Unsigned memo", "75.00", False)):
        canvas.setFont("Helvetica", 15)
        canvas.drawString(40, 330, label)
        canvas.drawString(360, 330, amount)
        if image:
            canvas.drawImage(ImageReader(logo), 40, 120, width=100, height=50)
        canvas.showPage()
    canvas.save()
    return path


def _save(source: Path, output: Path, session: dict, key: str = "src", annotations=None) -> None:
    export_binder({"sources": {key: str(source)},
                   "pages": [{"id": pid, "source": key, "index": i} for i, pid in enumerate(IDS)],
                   "annotations": [] if annotations is None else annotations,
                   "bookmarks": [], "session": session, "output": str(output)})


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


def _edit_text(path: Path, index: int, before: str, after: str, output: Path) -> None:
    listing = edit_copy_targets({"path": str(path), "pageIndex": index})
    target = next(item for item in listing["targets"] if item["text"] == before)
    spec = {"path": str(path), "pageIndex": index, "targetId": target["id"],
            "expectedSha256": listing["sha256"], "replacement": after}
    preview = edit_copy_preview(spec)
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})


def _replace_image(path: Path, index: int, png: Path, output: Path) -> None:
    listing = image_copy_targets({"path": str(path), "pageIndex": index})
    assert len(listing["targets"]) == 1
    spec = {"path": str(path), "pageIndex": index, "targetId": listing["targets"][0]["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(png),
            "expectedReplacementSha256": sha256(png.read_bytes()).hexdigest()}
    preview = image_copy_preview(spec)
    image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})


def _replace_page_image_pixels(
    path: Path, page_index: int, color: tuple[int, int, int], output: Path
) -> None:
    """Externally replace page image pixels with pikepdf without a LedgerPDF edit record."""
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


def _render_rgb(path: Path, page_index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        page = document[page_index]
        try:
            bitmap = page.render(
                scale=1,
                draw_annots=False,
                may_draw_forms=False,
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


def test_unchanged_save_and_reopen_keeps_every_signed_page_current(tmp_path):
    source, first, second = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "binder-2.pdf"
    state = _session()
    _save(source, first, state)
    envelope = _envelope(first)
    # Signed pages are measured although no tape links them; the unsigned page is not.
    assert envelope[session_store.EVIDENCE_SIGNED_KEY] is True
    assert set(envelope["evidence_text_v1"]) == {"pg_1", "pg_2", "pg_3"}
    assert set(envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_2", "pg_3"}
    assert all(
        session_store._is_sha256_hex(digest)
        for digest in envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY].values()
    )
    opened = _open(first)
    assert opened["changed_evidence_page_ids"] == [] and opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"] == state
    # A second Save from the reopened binder (its own pages as the source) is still unchanged.
    _resave(first, second, opened["session"])
    assert (_envelope(second)[session_store.EVIDENCE_SIGNED_VISUAL_KEY] ==
            envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY])
    again = _open(second)
    assert again["changed_evidence_page_ids"] == [] and again["session"] == state


def test_engine_text_edit_on_a_signed_unlinked_page_is_reported_only_for_that_page(tmp_path):
    source, binder, edited = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "edited.pdf"
    _save(source, binder, _session())
    _edit_text(binder, 2, "400.00", "450.00", edited)
    opened = _open(edited)
    assert opened["changed_evidence_page_ids"] == ["pg_3"]
    # No tape is linked, so no source jump is disabled and no edit is blocked.
    assert opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"]["footingExceptions"] == []
    # A changed signed page alone does not block a further edit, as before.
    chained = edit_copy_targets({"path": str(edited), "pageIndex": 0})
    target = next(item for item in chained["targets"] if item["text"] == "1,250.00")
    assert edit_copy_preview({"path": str(edited), "pageIndex": 0, "targetId": target["id"],
                              "expectedSha256": chained["sha256"], "replacement": "1,350.00"})
    # Once saved again, the edited page is the evidence of record and the next
    # reopen is quiet. The renderer has already given it a new identity.
    resaved = tmp_path / "resaved.pdf"
    _resave(edited, resaved, opened["session"])
    assert _open(resaved)["changed_evidence_page_ids"] == []


def test_engine_image_replacement_on_a_signed_page_is_reported(tmp_path):
    source, binder, edited = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "image.pdf"
    png = tmp_path / "new.png"
    Image.new("RGB", (200, 100), (20, 60, 215)).save(png)
    _save(source, binder, _session())
    _replace_image(binder, 1, png, edited)
    opened = _open(edited)
    # Pixels are invisible to the text hash; the recorded edit catches them.
    assert opened["changed_evidence_page_ids"] == ["pg_2"]
    assert opened["changed_linked_evidence_page_ids"] == []


def test_an_edit_on_an_unsigned_page_or_a_removed_signed_page_is_not_a_phantom(tmp_path):
    source, binder, edited = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "unsigned.pdf"
    # so_8 names a page that was later deleted from the binder: history, not live evidence.
    state = _session([_record("so_5", "preparer", ["pg_1", "pg_2"]),
                      {**_record("so_8", "reviewer", ["pg_3"]),
                       "pages": [{"id": "pg_9", "fingerprint": A, "sourceIndex": 9}]}])
    _save(source, binder, state)
    envelope = _envelope(binder)
    assert set(envelope["evidence_text_v1"]) == {"pg_1", "pg_2"}
    assert set(envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_2"}
    assert _open(binder)["changed_evidence_page_ids"] == []
    _edit_text(binder, 3, "75.00", "95.00", edited)
    assert _open(edited)["changed_evidence_page_ids"] == []


def test_external_image_pixel_change_on_signed_page_without_edit_history_is_reported(tmp_path):
    source, binder = _source(tmp_path), tmp_path / "binder.pdf"
    tampered, resaved = tmp_path / "tampered.pdf", tmp_path / "resaved.pdf"
    state = _session()
    _save(source, binder, state)
    _replace_page_image_pixels(binder, 1, (20, 60, 215), tampered)

    # Text, geometry, editable session, and absence of LedgerPDF edit provenance
    # all stay intact while page two's rendered image pixels visibly change.
    assert _page_text(binder, 1) == _page_text(tampered, 1)
    with pikepdf.open(binder) as before_pdf, pikepdf.open(tampered) as after_pdf:
        assert (session_store.page_geometry_fingerprint(before_pdf) ==
                session_store.page_geometry_fingerprint(after_pdf))
        assert read_edit_provenance(after_pdf) is None
    before_img, after_img = _render_rgb(binder, 1), _render_rgb(tampered, 1)
    assert ImageChops.difference(before_img, after_img).getbbox() is not None
    before_pixel, after_pixel = before_img.getpixel((90, 255)), after_img.getpixel((90, 255))
    assert before_pixel[0] > 180 and before_pixel[2] < 60
    assert after_pixel[2] > 180 and after_pixel[0] < 60
    for untouched in (0, 2, 3):
        assert _render_rgb(binder, untouched).tobytes() == _render_rgb(tampered, untouched).tobytes()

    opened = _open(tampered)
    assert opened["changed_evidence_page_ids"] == ["pg_2"]
    assert opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"] == state

    # An ordinary resave re-anchors the visual evidence of record.
    _resave(tampered, resaved, opened["session"])
    assert _open(resaved)["changed_evidence_page_ids"] == []


def test_external_image_change_on_unsigned_page_and_unsigned_session_output_unchanged(tmp_path):
    source = _source(tmp_path)
    # Sign only pg_1 and pg_3; pg_2 (which carries the image) is unsigned.
    signed_other, tampered_other = tmp_path / "signed-other.pdf", tmp_path / "tampered-other.pdf"
    state = _session([_record("so_5", "preparer", ["pg_1"]), _record("so_7", "preparer", ["pg_3"])])
    _save(source, signed_other, state)
    envelope = _envelope(signed_other)
    assert set(envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_3"}
    _replace_page_image_pixels(signed_other, 1, (20, 60, 215), tampered_other)
    assert _open(tampered_other)["changed_evidence_page_ids"] == []

    # Unsigned sessions (with or without linked tapes) emit no signed-page visual keys
    # and keep existing tape-evidence policy unchanged.
    unsigned_plain = tmp_path / "unsigned-plain.pdf"
    plain_state = {
        "formatVersion": 14, "seq": 1, "sources": [], "marks": [], "footingExceptions": [],
        "pages": [{"id": pid, "source": "src", "index": i, "rotate": 0} for i, pid in enumerate(IDS)],
    }
    _save(source, unsigned_plain, plain_state)
    plain_envelope = _envelope(unsigned_plain)
    assert session_store.EVIDENCE_SIGNED_KEY not in plain_envelope
    assert session_store.EVIDENCE_SIGNED_VISUAL_KEY not in plain_envelope
    assert "evidence_text_v1" not in plain_envelope

    unsigned_linked = tmp_path / "unsigned-linked.pdf"
    unsigned_linked_changed = tmp_path / "unsigned-linked-changed.pdf"
    linked_state = {
        **plain_state,
        "tapes": [{"id": "tp_1", "entries": [{"operator": "+", "amount": "8,175.00",
                   "source": {"page": "pg_2", "rect": [0.1, 0.1, 0.2, 0.2]}}]}],
    }
    _save(source, unsigned_linked, linked_state)
    linked_envelope = _envelope(unsigned_linked)
    assert session_store.EVIDENCE_SIGNED_KEY not in linked_envelope
    assert session_store.EVIDENCE_SIGNED_VISUAL_KEY not in linked_envelope
    assert set(linked_envelope["evidence_text_v1"]) == {"pg_2"}
    _replace_page_image_pixels(unsigned_linked, 1, (20, 60, 215), unsigned_linked_changed)
    assert _open(unsigned_linked_changed)["changed_evidence_page_ids"] == []


def test_printed_text_changed_by_another_program_is_reported(tmp_path):
    source, binder, changed = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "changed.pdf"
    _save(source, binder, _session())
    with pikepdf.open(binder) as pdf:
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 15 Tf 40 330 Td (Cash lead revised) Tj ET")
        pdf.save(changed)
    assert _open(changed)["changed_evidence_page_ids"] == ["pg_1"]


def test_existing_binder_written_before_signed_page_hashing_stays_compatible(tmp_path):
    source, binder = _source(tmp_path), tmp_path / "binder.pdf"
    legacy, edited, migrated = (
        tmp_path / "legacy.pdf", tmp_path / "legacy-edited.pdf", tmp_path / "legacy-migrated.pdf"
    )
    _save(source, binder, _session())

    def older_writer(envelope):
        # The earlier writer hashed tape-linked pages only and set no signed flags/maps.
        envelope.pop(session_store.EVIDENCE_SIGNED_KEY)
        envelope.pop("evidence_text_v1")
        envelope.pop(session_store.EVIDENCE_SIGNED_VISUAL_KEY)

    _rewrite_envelope(binder, legacy, older_writer)
    opened = _open(legacy)
    assert opened["changed_evidence_page_ids"] == [], "an unchanged existing binder reopens current"
    # Its LedgerPDF edit history still proves a later change to a signed page.
    _edit_text(legacy, 2, "400.00", "450.00", edited)
    assert _open(edited)["changed_evidence_page_ids"] == ["pg_3"]
    # Resaving migrates the legacy binder to record visual evidence for live signed pages.
    _resave(legacy, migrated, opened["session"])
    assert set(_envelope(migrated)[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_2", "pg_3"}
    assert _open(migrated)["changed_evidence_page_ids"] == []


def test_prior_text_only_signed_envelope_stays_compatible_and_migrates_on_resave(tmp_path):
    source, binder = _source(tmp_path), tmp_path / "binder.pdf"
    prior = tmp_path / "prior-text-only.pdf"
    prior_text_changed = tmp_path / "prior-text-changed.pdf"
    prior_missing_text = tmp_path / "prior-missing-text.pdf"
    migrated = tmp_path / "migrated.pdf"
    migrated_tampered = tmp_path / "migrated-tampered.pdf"
    _save(source, binder, _session())

    # Simulate an envelope written with evidence_signed_v1 + evidence_text_v1
    # before evidence_signed_visual_v1 existed.
    _rewrite_envelope(
        binder, prior, lambda envelope: envelope.pop(session_store.EVIDENCE_SIGNED_VISUAL_KEY)
    )
    opened = _open(prior)
    assert opened["changed_evidence_page_ids"] == []

    # Prior text-evidence checks still operate on text-only signed envelopes.
    with pikepdf.open(prior) as pdf:
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 15 Tf 40 330 Td (Cash lead revised) Tj ET")
        pdf.save(prior_text_changed)
    assert _open(prior_text_changed)["changed_evidence_page_ids"] == ["pg_1"]

    _rewrite_envelope(
        prior, prior_missing_text, lambda envelope: envelope["evidence_text_v1"].pop("pg_3")
    )
    assert _open(prior_missing_text)["changed_evidence_page_ids"] == ["pg_3"]

    # Ordinary resave migrates the binder forward so later external pixel edits are caught.
    _resave(prior, migrated, opened["session"])
    assert set(_envelope(migrated)[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_2", "pg_3"}
    assert _open(migrated)["changed_evidence_page_ids"] == []

    _replace_page_image_pixels(migrated, 1, (20, 60, 215), migrated_tampered)
    assert _open(migrated_tampered)["changed_evidence_page_ids"] == ["pg_2"]


def test_a_signed_page_hash_missing_from_a_flagged_envelope_fails_closed(tmp_path):
    source, binder, damaged = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "damaged.pdf"
    _save(source, binder, _session())
    _rewrite_envelope(binder, damaged, lambda envelope: envelope["evidence_text_v1"].pop("pg_3"))
    assert _open(damaged)["changed_evidence_page_ids"] == ["pg_3"]


def test_visual_evidence_fails_conservatively_when_missing_malformed_or_unavailable(
    tmp_path, monkeypatch
):
    source, binder = _source(tmp_path), tmp_path / "binder.pdf"
    state = _session()
    _save(source, binder, state)

    missing_one = tmp_path / "missing-visual-one.pdf"
    _rewrite_envelope(
        binder, missing_one,
        lambda envelope: envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY].pop("pg_2"),
    )
    assert _open(missing_one)["changed_evidence_page_ids"] == ["pg_2"]

    bad_digest = tmp_path / "bad-visual-digest.pdf"
    _rewrite_envelope(
        binder, bad_digest,
        lambda envelope: envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY].__setitem__("pg_2", "not-hex"),
    )
    assert _open(bad_digest)["changed_evidence_page_ids"] == ["pg_2"]

    bad_container = tmp_path / "bad-visual-container.pdf"
    _rewrite_envelope(
        binder, bad_container,
        lambda envelope: envelope.__setitem__(session_store.EVIDENCE_SIGNED_VISUAL_KEY, None),
    )
    assert _open(bad_container)["changed_evidence_page_ids"] == ["pg_1", "pg_2", "pg_3"]

    # Reopen-time single-page render failure flags only the affected signed page
    # while keeping the editable session available.
    calls = {"n": 0}
    real_render = session_store._render_visual_digest

    def fail_page_two(page):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated page render failure")
        return real_render(page)

    monkeypatch.setattr(session_store, "_render_visual_digest", fail_page_two)
    partial = _open(binder)
    assert partial["changed_evidence_page_ids"] == ["pg_2"]
    assert partial["session"] == state

    # Reopen-time full render failure flags every signed page conservatively.
    monkeypatch.setattr(
        session_store, "_render_visual_digest", lambda _page: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    all_failed = _open(binder)
    assert all_failed["changed_evidence_page_ids"] == ["pg_1", "pg_2", "pg_3"]
    assert all_failed["session"] == state
    monkeypatch.undo()

    # Save-time bounded-render unavailability (oversized signed page > 20,000 pt)
    # still saves the session, proves the other signed pages, and flags only the
    # unprovable page on reopen.
    oversized = tmp_path / "oversized.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(500, 400))
        pdf.add_blank_page(page_size=(500, 400))
        pdf.pages[1].obj["/MediaBox"] = Array([0, 0, 25000, 400])
        pdf.add_blank_page(page_size=(500, 400))
        pdf.add_blank_page(page_size=(500, 400))
        session_store.embed_session(pdf, state)
        pdf.save(oversized)
    oversized_envelope = _envelope(oversized)
    assert set(oversized_envelope[session_store.EVIDENCE_SIGNED_VISUAL_KEY]) == {"pg_1", "pg_3"}
    opened_oversized = _open(oversized)
    assert opened_oversized["changed_evidence_page_ids"] == ["pg_2"]
    assert opened_oversized["session"] == state


def test_annotations_and_signoff_history_survive_visual_evidence_checks(tmp_path):
    source = _source(tmp_path)
    annotated_source = tmp_path / "annotated-source.pdf"
    with pikepdf.open(source) as pdf:
        pdf.pages[1].obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([300, 100, 320, 120]),
            Contents=String("Client memo"), NM=String("client-note-1"),
        ))])
        pdf.save(annotated_source)

    signoffs = [
        _record("so_5", "preparer", ["pg_1", "pg_2"]),
        _record("so_6", "reviewer", ["pg_1", "pg_2"]),
        _record("so_7", "preparer", ["pg_1", "pg_2"], supersedes=["so_5"]),
        {**_record("so_8", "preparer", ["pg_3"]),
         "pages": [{"id": "pg_9", "fingerprint": A, "sourceIndex": 9}]},
    ]
    state = _session(signoffs)
    annotations = [
        {"kind": "tick", "page": "pg_1", "nx": 0.75, "ny": 0.25, "author": "PR"},
        {"kind": "note", "page": "pg_2", "nx": 0.2, "ny": 0.3, "note": "Checked scan", "author": "RV"},
    ]
    first, second, tampered = (
        tmp_path / "annot-first.pdf", tmp_path / "annot-second.pdf", tmp_path / "annot-tampered.pdf"
    )
    _save(annotated_source, first, state, annotations=annotations)

    def annot_summary(path: Path) -> tuple[int, list[str]]:
        with pikepdf.open(path) as pdf:
            wpt_count = sum(
                1 for page in pdf.pages for annot in page.obj.get(Name("/Annots"), [])
                if session_store.WPT_DATA in annot
            )
            client_notes = [
                str(annot.get(Name("/NM"), ""))
                for annot in pdf.pages[1].obj.get(Name("/Annots"), [])
                if session_store.WPT_DATA not in annot
            ]
            return wpt_count, client_notes

    assert annot_summary(first) == (2, ["client-note-1"])
    opened = _open(first)
    assert opened["changed_evidence_page_ids"] == []
    assert opened["session"] == state

    _resave(first, second, opened["session"], annotations=annotations)
    assert annot_summary(second) == (2, ["client-note-1"])
    reopened = _open(second)
    assert reopened["changed_evidence_page_ids"] == []
    assert reopened["session"] == state

    _replace_page_image_pixels(second, 1, (20, 60, 215), tampered)
    assert annot_summary(tampered) == (2, ["client-note-1"])
    after_tamper = _open(tampered)
    assert after_tamper["changed_evidence_page_ids"] == ["pg_2"]
    assert after_tamper["session"] == state
