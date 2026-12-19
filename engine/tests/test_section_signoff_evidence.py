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
from PIL import Image

from workpaper_engine import session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.cli import handle
from workpaper_engine.edit_copy import edit_copy_apply, edit_copy_preview, edit_copy_targets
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


def _save(source: Path, output: Path, session: dict, key: str = "src") -> None:
    export_binder({"sources": {key: str(source)},
                   "pages": [{"id": pid, "source": key, "index": i} for i, pid in enumerate(IDS)],
                   "annotations": [], "bookmarks": [], "session": session, "output": str(output)})


def _resave(binder: Path, output: Path, session: dict) -> None:
    """The app's second Save: a de-marked working copy is the only source."""
    working = output.with_name(f"{output.stem}-working.pdf")
    assert handle({"cmd": "clean_copy", "path": str(binder), "output": str(working)})["ok"] is True
    _save(working, output, session, key="binder")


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


def test_unchanged_save_and_reopen_keeps_every_signed_page_current(tmp_path):
    source, first, second = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "binder-2.pdf"
    state = _session()
    _save(source, first, state)
    envelope = _envelope(first)
    # Signed pages are measured although no tape links them; the unsigned page is not.
    assert envelope[session_store.EVIDENCE_SIGNED_KEY] is True
    assert set(envelope["evidence_text_v1"]) == {"pg_1", "pg_2", "pg_3"}
    opened = _open(first)
    assert opened["changed_evidence_page_ids"] == [] and opened["changed_linked_evidence_page_ids"] == []
    assert opened["session"] == state
    # A second Save from the reopened binder (its own pages as the source) is still unchanged.
    _resave(first, second, opened["session"])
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
    assert set(_envelope(binder)["evidence_text_v1"]) == {"pg_1", "pg_2"}
    assert _open(binder)["changed_evidence_page_ids"] == []
    _edit_text(binder, 3, "75.00", "95.00", edited)
    assert _open(edited)["changed_evidence_page_ids"] == []


def test_printed_text_changed_by_another_program_is_reported(tmp_path):
    source, binder, changed = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "changed.pdf"
    _save(source, binder, _session())
    with pikepdf.open(binder) as pdf:
        pdf.pages[0].Contents = pdf.make_stream(b"BT /F1 15 Tf 40 330 Td (Cash lead revised) Tj ET")
        pdf.save(changed)
    assert _open(changed)["changed_evidence_page_ids"] == ["pg_1"]


def test_existing_binder_written_before_signed_page_hashing_stays_compatible(tmp_path):
    source, binder = _source(tmp_path), tmp_path / "binder.pdf"
    legacy, edited = tmp_path / "legacy.pdf", tmp_path / "legacy-edited.pdf"
    _save(source, binder, _session())

    def older_writer(envelope):
        # The earlier writer hashed tape-linked pages only and set no flag.
        envelope.pop(session_store.EVIDENCE_SIGNED_KEY)
        envelope.pop("evidence_text_v1")

    _rewrite_envelope(binder, legacy, older_writer)
    opened = _open(legacy)
    assert opened["changed_evidence_page_ids"] == [], "an unchanged existing binder reopens current"
    # Its LedgerPDF edit history still proves a later change to a signed page.
    _edit_text(legacy, 2, "400.00", "450.00", edited)
    assert _open(edited)["changed_evidence_page_ids"] == ["pg_3"]


def test_a_signed_page_hash_missing_from_a_flagged_envelope_fails_closed(tmp_path):
    source, binder, damaged = _source(tmp_path), tmp_path / "binder.pdf", tmp_path / "damaged.pdf"
    _save(source, binder, _session())
    _rewrite_envelope(binder, damaged, lambda envelope: envelope["evidence_text_v1"].pop("pg_3"))
    assert _open(damaged)["changed_evidence_page_ids"] == ["pg_3"]
