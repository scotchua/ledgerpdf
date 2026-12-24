"""End-to-end provenance and linked-evidence checks on saved synthetic binders."""

from hashlib import sha256
import json

import pikepdf
from pikepdf import Dictionary, Name
from PIL import Image
import pytest

from workpaper_engine import edit_copy, session_store
from workpaper_engine.edit_copy import EDIT_RECORD, read_edit_provenance, write_edit_provenance
from workpaper_engine.native_editor.api import native_edit_apply, native_edit_preview
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.object_editor import insert_vector_bytes
from workpaper_engine.native_editor.session_manager import EditSession


PAGE_IDS = ["first", "previously-edited", "third", "unaffected"]
EVIDENCE_BOX = [0.10, 0.13, 0.25, 0.22]
SECOND_PAGE_REVISION = sha256(b"a previous edit to page two").hexdigest()


def _revision(record, page_id):
    fields = [record["parentSha256"], record["targetId"], record["editedAt"], page_id]
    return sha256(json.dumps(fields, separators=(",", ":")).encode("utf-8")).hexdigest()


def _binder(path, history="cumulative", *, extra_revisions=None):
    stamp = {
        "parentSha256": sha256(b"older synthetic source").hexdigest(),
        "targetId": "older-edit",
        "pageIndex": 1,
        "pageId": PAGE_IDS[1],
        "before": "original",
        "after": "edited",
        "actor": "user",
        "editedAt": "2026-01-02T03:04:05Z",
    }
    prior_revisions = {PAGE_IDS[1]: SECOND_PAGE_REVISION, **(extra_revisions or {})}
    if history == "legacy":
        stamp["kind"] = "image"
        prior_revisions = {PAGE_IDS[1]: _revision(stamp, PAGE_IDS[1])}
    else:
        stamp["evidenceRevisions"] = prior_revisions

    with pikepdf.Pdf.new() as pdf:
        font = Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))
        for _ in PAGE_IDS:
            page = pdf.add_blank_page(page_size=(300, 300))
            page.Resources = Dictionary(Font=Dictionary(F1=font))
            page.Contents = pdf.make_stream(b"BT /F1 12 Tf 33 240 Td (42.00) Tj ET")
        write_edit_provenance(pdf, stamp)
        session = {
            "formatVersion": 14,
            "pages": [{"id": page_id, "status": "prepared"} for page_id in PAGE_IDS],
            "tapes": [{
                "id": "test-tape",
                "page": PAGE_IDS[0],
                "entries": [
                    {
                        "op": "+", "amount": "42.00", "cents": 4200,
                        "source": {"page": page_id, "text": "42.00", "rect": EVIDENCE_BOX},
                    }
                    for page_id in PAGE_IDS
                ],
                "totalCents": 16800,
            }],
        }
        session_store.embed_session(pdf, session)
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        saved = session_store.read_session(pdf)
        assert saved["payload_intact"] and saved["geometry_matches"]
        assert saved["changed_linked_evidence_page_ids"] == []
    return prior_revisions


def _vector(box):
    return {"shape": "rectangle", "bbox": box, "fillRgb": [0, 1, 0]}


def _vector_step(session, page):
    shape = _vector([170, 170, 182, 182])
    session.apply(
        "insert_vector", page, "Insert a green rectangle", shape,
        lambda pdf_bytes: insert_vector_bytes(pdf_bytes, page, shape),
    )


@pytest.mark.parametrize("history", ["cumulative", "legacy"])
def test_session_persists_each_applied_page_revision_and_keeps_unrelated_history(tmp_path, history):
    source = tmp_path / "binder.pdf"
    existing_revisions = _binder(source, history)
    source_bytes = source.read_bytes()
    session = EditSession(source_bytes, str(source))
    _vector_step(session, 0)
    _vector_step(session, 2)
    session.undo()

    for pages in [(0,), (0, 2)]:
        if len(pages) == 2:
            session.redo()
        output = tmp_path / f"published-{len(pages)}.pdf"
        result = session.finalize_and_publish(str(output))
        assert result["stepsApplied"] == len(pages)
        assert result["outputSha256"] == sha256(output.read_bytes()).hexdigest()
        with pikepdf.open(output) as pdf, pikepdf.open(source) as original:
            record = read_edit_provenance(pdf)
            assert record["parentSha256"] == sha256(source_bytes).hexdigest()
            assert record["pageIndex"] == 0 and record["pageId"] == PAGE_IDS[0]
            assert record["evidenceRevisions"] == {
                **existing_revisions,
                **{PAGE_IDS[index]: _revision(record, PAGE_IDS[index]) for index in pages},
            }
            saved = session_store.read_session(pdf)
            assert saved["payload_intact"] and saved["geometry_matches"]
            assert set(saved["changed_linked_evidence_page_ids"]) == {PAGE_IDS[index] for index in pages}
            assert saved["session"]["tapes"] == session_store.read_session(original)["session"]["tapes"]
            for index, page in enumerate(pdf.pages):
                assert ("/WPT_EditObjects" in page.obj) == (index in pages)
    assert source.read_bytes() == source_bytes


@pytest.fixture
def linked_edit(tmp_path):
    source = tmp_path / "linked.pdf"
    _binder(source)
    original_bytes = source.read_bytes()
    command = {
        "path": str(source),
        "expectedSha256": sha256(original_bytes).hexdigest(),
        "pageIndex": 0,
        "operations": [{
            "kind": "insert_vector",
            "spec": _vector([33, 45, 53, 65]),
            "refuseOverlap": False,
        }],
        "scale": 0.5,
    }
    preview = native_edit_preview(command)
    assert preview["evidenceImpact"]["invalidatedLinks"] == [
        {"kind": "tape-operand", "tapeId": "test-tape", "rowIndex": 0, "text": "42.00"},
    ]
    apply_command = {
        **command,
        "output": str(tmp_path / "copy.pdf"),
        "previewId": preview["previewId"],
        "expectedEditedSha256": preview["editedSha256"],
    }
    return source, original_bytes, preview, apply_command


def test_apply_accepts_later_literal_acknowledgement_of_same_preview(linked_edit):
    source, before, preview, apply = linked_edit
    assert native_edit_preview({**apply, "acknowledgeEvidenceImpact": True})["previewId"] == preview["previewId"]

    result = native_edit_apply({**apply, "acknowledgeEvidenceImpact": True})
    assert result["previewId"] == preview["previewId"]
    assert result["editedSha256"] == preview["editedSha256"]
    assert result["evidenceImpact"]["invalidatedLinks"] == preview["evidenceImpact"]["invalidatedLinks"]
    assert source.read_bytes() == before
    with pikepdf.open(result["output"]) as pdf:
        record = read_edit_provenance(pdf)
        assert record["targetId"] == preview["previewId"]
        assert record["evidenceRevisions"][PAGE_IDS[1]] == SECOND_PAGE_REVISION
        saved = session_store.read_session(pdf)
        assert saved["payload_intact"] and saved["geometry_matches"]
        assert saved["changed_linked_evidence_page_ids"] == [PAGE_IDS[0]]


@pytest.mark.parametrize("ack", [
    pytest.param({}, id="missing"),
    pytest.param({"acknowledgeEvidenceImpact": False}, id="false"),
    pytest.param({"acknowledgeEvidenceImpact": None}, id="null"),
    pytest.param({"acknowledgeEvidenceImpact": 1}, id="number"),
    pytest.param({"acknowledgeEvidenceImpact": "true"}, id="string"),
])
def test_linked_edit_refuses_without_literal_acknowledgement(tmp_path, linked_edit, ack):
    source, before, preview, apply = linked_edit
    with pytest.raises(NativeEditRefusal) as error:
        native_edit_apply({**apply, **ack})
    assert error.value.code == "EVIDENCE_IMPACT_UNACKNOWLEDGED"
    assert error.value.details["evidenceImpact"] == preview["evidenceImpact"]
    assert not (tmp_path / "copy.pdf").exists()
    assert source.read_bytes() == before


@pytest.mark.parametrize(("changes", "code"), [
    ({"previewId": "absent"}, "PREVIEW_MISMATCH"),
    ({"pageIndex": 2}, "PREVIEW_MISMATCH"),
    ({"operations": [{"kind": "insert_vector", "spec": _vector([170, 170, 182, 182])}]}, "PREVIEW_MISMATCH"),
    ({"expectedEditedSha256": "f" * 64}, "PREVIEW_MISMATCH"),
    ({"expectedSha256": "f" * 64}, "SOURCE_CHANGED"),
])
def test_acknowledgement_does_not_bypass_preview_or_digest_checks(tmp_path, linked_edit, changes, code):
    source, before, _, apply = linked_edit
    with pytest.raises(NativeEditRefusal) as error:
        native_edit_apply({**apply, **changes, "acknowledgeEvidenceImpact": True})
    assert error.value.code == code
    assert not (tmp_path / "copy.pdf").exists()
    assert source.read_bytes() == before


def test_acknowledgement_does_not_bypass_published_image_bytes_or_exclusive_output(tmp_path, linked_edit):
    source, before, _, command = linked_edit
    image = tmp_path / "insert.png"
    Image.new("RGB", (20, 20), "green").save(image)
    command["operations"] = [{
        "kind": "insert_image",
        "imagePath": str(image),
        "spec": {"bbox": [33, 45, 53, 65]},
        "refuseOverlap": False,
    }]
    preview = native_edit_preview(command)
    assert preview["evidenceImpact"]["invalidatedLinks"]
    apply = {
        **command, "previewId": preview["previewId"],
        "expectedEditedSha256": preview["editedSha256"], "acknowledgeEvidenceImpact": True,
    }

    original_image = image.read_bytes()
    Image.new("RGB", (20, 20), "orange").save(image)
    with pytest.raises(NativeEditRefusal) as error:
        native_edit_apply(apply)
    assert error.value.code == "PREVIEW_MISMATCH"
    destination = tmp_path / "copy.pdf"
    assert not destination.exists()

    image.write_bytes(original_image)
    destination.write_bytes(b"leave these bytes intact")
    with pytest.raises(FileExistsError):
        native_edit_apply(apply)
    assert destination.read_bytes() == b"leave these bytes intact"
    assert source.read_bytes() == before


def test_damaged_prior_revision_refuses_session_publish(tmp_path):
    source = tmp_path / "binder.pdf"
    _binder(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.Root[EDIT_RECORD]["/EvidenceRevisions"] = pikepdf.String('{"first":"invalid"}')
        pdf.save(source)
    session = EditSession(source.read_bytes(), str(source))
    _vector_step(session, 0)
    output = tmp_path / "copy.pdf"
    with pytest.raises(ValueError, match="damaged LedgerPDF edit record"):
        session.finalize_and_publish(str(output))
    assert not output.exists()


def test_combined_revision_count_limit_remains_enforced(tmp_path, monkeypatch):
    source = tmp_path / "binder.pdf"
    _binder(source)
    monkeypatch.setattr(edit_copy, "MAX_EVIDENCE_REVISIONS", 2)
    session = EditSession(source.read_bytes(), str(source))
    _vector_step(session, 0)
    _vector_step(session, 2)
    output = tmp_path / "copy.pdf"

    with pytest.raises(ValueError, match="damaged evidence edit history"):
        session.finalize_and_publish(str(output))
    assert not output.exists()
    session.undo()
    session.finalize_and_publish(str(output))
    assert output.exists()


def test_combined_revision_history_must_fit_reader_size_limit(tmp_path):
    source = tmp_path / "binder.pdf"
    revisions = {f"prior-{i:0194d}": SECOND_PAGE_REVISION for i in range(1850)}
    # Start from valid history that can fit one more page revision but not two.
    revisions.update({"x" * 85: SECOND_PAGE_REVISION, "y" * 87: SECOND_PAGE_REVISION})
    saved_revisions = _binder(source, extra_revisions=revisions)
    assert len(json.dumps(saved_revisions, separators=(",", ":"))) == 499_900
    session = EditSession(source.read_bytes(), str(source))
    _vector_step(session, 0)
    _vector_step(session, 2)
    output = tmp_path / "copy.pdf"

    with pytest.raises(ValueError, match="damaged LedgerPDF edit record"):
        session.finalize_and_publish(str(output))
    assert not output.exists()
    session.undo()
    session.finalize_and_publish(str(output))
    with pikepdf.open(output) as pdf:
        assert len(read_edit_provenance(pdf)["evidenceRevisions"]) == len(revisions) + 2
