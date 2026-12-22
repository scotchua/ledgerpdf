"""Regression tests for preserving unnamed supported sibling identities across
status copies, serial saves, partial imports, and repeat XFDF imports (xfdf-review-6).
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pytest

from workpaper_engine.comment_status_copy import (
    CommentStatusRefusal,
    read_comment_statuses,
    set_comment_status_copy,
)
from workpaper_engine.source_comments import source_comments
from workpaper_engine.xfdf_exchange import XfdfRefusal, _stable_nm, export_xfdf, import_xfdf

XFDF_NS = "http://ns.adobe.com/xfdf/"


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _make_ap_stream(pdf: pikepdf.Pdf) -> Stream:
    return Stream(pdf, b"q 0 0 1 rg 0 0 10 10 re f Q", Type=Name.XObject, Subtype=Name.Form, BBox=Array([0, 0, 10, 10]))


def _make_note(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    rect: list[float],
    contents: str,
    author: str = "Preparer",
    *,
    nm: str | None = None,
    with_ap: bool = False,
    with_popup: bool = False,
    irt: Dictionary | None = None,
    flags: int = 4,
) -> tuple[Dictionary, Dictionary | None]:
    fields: dict = dict(
        Type=Name.Annot,
        Subtype=Name.Text,
        Rect=Array(rect),
        Contents=contents,
        T=author,
        F=flags,
        P=page_obj,
    )
    if nm is not None:
        fields["NM"] = nm
    if with_ap:
        fields["AP"] = Dictionary(N=pdf.make_indirect(_make_ap_stream(pdf)))
    if irt is not None:
        fields["IRT"] = irt
        fields["RT"] = Name.R
    note = pdf.make_indirect(Dictionary(**fields))
    popup = None
    if with_popup:
        popup = pdf.make_indirect(Dictionary(
            Type=Name.Annot,
            Subtype=Name.Popup,
            Rect=Array([rect[0] + 30, rect[1], rect[2] + 150, rect[3] + 60]),
            Parent=note,
            Open=False,
            P=page_obj,
        ))
        note["/Popup"] = popup
    return note, popup


def _parent_id_at_slot(pdf_path: Path, page_index: int, slot: int) -> str:
    digest = _sha(pdf_path)
    listing = source_comments({"path": str(pdf_path), "pages": [page_index], "expected_sha256": digest})
    return next(row["id"] for row in listing["pages"][0]["rows"] if row["slot"] == slot)


def _snapshot_annots(path: Path) -> list[list[tuple]]:
    with pikepdf.open(path) as pdf:
        targets = {
            annot.objgen: (p_idx, slot)
            for p_idx, page in enumerate(pdf.pages)
            for slot, annot in enumerate(page.obj.get("/Annots", []))
        }
        pages = []
        for page in pdf.pages:
            rows = []
            for annot in page.obj.get("/Annots", []):
                ap_bytes = None
                if "/AP" in annot and "/N" in annot["/AP"]:
                    ap_bytes = bytes(annot["/AP"]["/N"].read_bytes())
                rows.append((
                    str(annot.get("/Subtype", "")),
                    str(annot.get("/NM", "")),
                    str(annot.get("/Contents", "")),
                    str(annot.get("/T", "")),
                    str(annot.get("/State", "")),
                    str(annot.get("/StateModel", "")),
                    str(annot.get("/RT", "")),
                    targets[annot["/IRT"].objgen] if "/IRT" in annot else None,
                    "/Popup" in annot,
                    ap_bytes,
                ))
            pages.append(rows)
        return pages


def _assert_all_irt_exact(path: Path, expected_links: dict[tuple[int, int], tuple[int, int]]) -> None:
    with pikepdf.open(path) as pdf:
        for (child_p, child_s), (parent_p, parent_s) in expected_links.items():
            child = pdf.pages[child_p].obj["/Annots"][child_s]
            parent = pdf.pages[parent_p].obj["/Annots"][parent_s]
            assert "/IRT" in child
            assert child["/IRT"].objgen == parent.objgen
            assert parent.objgen != (0, 0)


def test_same_page_unrelated_unnamed_siblings_roundtrip(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        n1, pop1 = _make_note(pdf, page.obj, [72, 700, 92, 720], "First note", "Alice", with_ap=True, with_popup=True)
        n2, pop2 = _make_note(pdf, page.obj, [140, 700, 160, 720], "Second sibling", "Bob", with_ap=True, with_popup=True)
        page.obj["/Annots"] = Array([n1, pop1, n2, pop2])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    exp = export_xfdf({"path": str(source), "output_path": str(xfdf)})
    assert exp["exportedCount"] == 2
    xfdf_sha = _sha(xfdf)

    pid0 = _parent_id_at_slot(source, 0, 0)
    status_pdf = tmp_path / "status.pdf"
    st = set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": pid0, "status": "Rejected",
        "author": "Reviewer 1", "expected_sha256": orig_sha,
    })
    status_sha = _sha(status_pdf)

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(status_pdf), "xfdf_path": str(xfdf), "output_path": str(imp1)})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 2
    assert _snapshot_annots(imp1) == _snapshot_annots(status_pdf)

    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 2
    assert _snapshot_annots(imp2) == _snapshot_annots(status_pdf)

    _assert_all_irt_exact(imp2, {(0, 4): (0, 0)})
    with pikepdf.open(imp2) as pdf:
        annots = pdf.pages[0].obj["/Annots"]
        assert len(annots) == 5
        assert str(annots[0]["/NM"]) == st["parentName"]
        assert str(annots[2]["/NM"]) != str(annots[0]["/NM"])
        assert str(annots[2]["/NM"]).startswith("lpdf-")
        assert "/NM" not in annots[1] and "/NM" not in annots[3]
        assert annots[0]["/Popup"].objgen == annots[1].objgen
        assert annots[2]["/Popup"].objgen == annots[3].objgen

    assert _sha(source) == orig_sha
    assert _sha(xfdf) == xfdf_sha
    assert _sha(status_pdf) == status_sha


def test_cross_page_unnamed_sibling_roundtrip(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page()
        p1 = pdf.add_blank_page()
        n0, _ = _make_note(pdf, p0.obj, [72, 700, 92, 720], "Page zero note", "Alice")
        n1, _ = _make_note(pdf, p1.obj, [72, 700, 92, 720], "Page one sibling", "Bob")
        p0.obj["/Annots"] = Array([n0])
        p1.obj["/Annots"] = Array([n1])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == 2
    xfdf_sha = _sha(xfdf)

    pid0 = _parent_id_at_slot(source, 0, 0)
    status_pdf = tmp_path / "status.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": pid0, "status": "Rejected",
        "author": "Reviewer 1", "expected_sha256": orig_sha,
    })

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(status_pdf), "xfdf_path": str(xfdf), "output_path": str(imp1)})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 2
    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 2
    _assert_all_irt_exact(imp2, {(0, 1): (0, 0)})
    with pikepdf.open(imp2) as pdf:
        assert len(pdf.pages[0].obj["/Annots"]) == 2
        assert len(pdf.pages[1].obj["/Annots"]) == 1
    assert _sha(source) == orig_sha
    assert _sha(xfdf) == xfdf_sha


@pytest.mark.parametrize("target_slot", [0, 2])
def test_unnamed_reply_sibling_roundtrip(tmp_path: Path, target_slot: int):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        parent, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "Parent note", "Alice")
        reply, _ = _make_note(pdf, page.obj, [92, 700, 112, 720], "Unnamed reply", "Bob", irt=parent)
        sibling, _ = _make_note(pdf, page.obj, [160, 700, 180, 720], "Unrelated sibling", "Carol")
        page.obj["/Annots"] = Array([parent, reply, sibling])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == 3

    pid = _parent_id_at_slot(source, 0, target_slot)
    status_pdf = tmp_path / "status.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": pid, "status": "Rejected",
        "author": "Reviewer 1", "expected_sha256": orig_sha,
    })

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(status_pdf), "xfdf_path": str(xfdf), "output_path": str(imp1)})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 3

    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 3

    _assert_all_irt_exact(imp2, {(0, 1): (0, 0), (0, 3): (0, target_slot)})
    with pikepdf.open(imp2) as pdf:
        assert len(pdf.pages[0].obj["/Annots"]) == 4
    assert _sha(source) == orig_sha


def test_two_distinct_identical_unnamed_comments_stay_distinct(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        n1, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "Exact tie $8,175", "Pat")
        n2, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "Exact tie $8,175", "Pat")
        page.obj["/Annots"] = Array([n1, n2])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == 2

    pid0 = _parent_id_at_slot(source, 0, 0)
    status_pdf = tmp_path / "status.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": pid0, "status": "Rejected",
        "author": "Reviewer 1", "expected_sha256": orig_sha,
    })

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(status_pdf), "xfdf_path": str(xfdf), "output_path": str(imp1)})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 2
    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2)})
    assert r2["importedCount"] == 0

    with pikepdf.open(imp2) as pdf:
        first, second, decision = pdf.pages[0].obj["/Annots"]
        assert first.objgen != second.objgen
        assert str(first["/NM"]) != str(second["/NM"])
        assert decision["/IRT"].objgen == first.objgen != second.objgen
    assert _sha(source) == orig_sha


def test_serial_saves_same_text_across_pages_with_agent_attribution(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page()
        p1 = pdf.add_blank_page()
        n0, _ = _make_note(pdf, p0.obj, [72, 700, 92, 720], "Shared text note", "Preparer")
        n1, _ = _make_note(pdf, p1.obj, [72, 700, 92, 720], "Shared text note", "Preparer")
        p0.obj["/Annots"] = Array([n0])
        p1.obj["/Annots"] = Array([n1])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == 2
    annots_xml = etree.parse(str(xfdf)).getroot().find(f"{{{XFDF_NS}}}annots")
    nm0, nm1 = annots_xml[0].get("name"), annots_xml[1].get("name")
    assert nm0 != nm1

    step1 = tmp_path / "step1.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(step1),
        "page_index": 0, "parent_id": _parent_id_at_slot(source, 0, 0),
        "status": "Rejected", "author": "Agent Reviewer A", "actor_kind": "agent",
        "expected_sha256": _sha(source),
    })
    step2 = tmp_path / "step2.pdf"
    set_comment_status_copy({
        "path": str(step1), "output_path": str(step2),
        "page_index": 1, "parent_id": _parent_id_at_slot(step1, 1, 0),
        "status": "Accepted", "author": "Agent Reviewer B", "actor_kind": "agent",
        "expected_sha256": _sha(step1),
    })
    step3 = tmp_path / "step3.pdf"
    set_comment_status_copy({
        "path": str(step2), "output_path": str(step3),
        "page_index": 0, "parent_id": _parent_id_at_slot(step2, 0, 0),
        "status": "Completed", "author": "Agent Reviewer C", "actor_kind": "agent",
        "expected_sha256": _sha(step2),
    })

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(step3), "xfdf_path": str(xfdf), "output_path": str(imp1)})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 2
    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2)})
    assert r2["importedCount"] == 0

    _assert_all_irt_exact(imp2, {(0, 1): (0, 0), (0, 2): (0, 0), (1, 1): (1, 0)})
    statuses = read_comment_statuses({"path": str(imp2)})
    assert statuses["latestStatusByParent"] == {nm0: "Completed", nm1: "Accepted"}
    assert [(e["state"], e["author"]) for e in statuses["historyByParent"][nm0]] == [
        ("Rejected", "Agent Reviewer A"),
        ("Completed", "Agent Reviewer C"),
    ]
    assert [(e["state"], e["author"]) for e in statuses["historyByParent"][nm1]] == [
        ("Accepted", "Agent Reviewer B"),
    ]
    assert _sha(source) == orig_sha


def test_unsupported_siblings_earlier_in_annots_preserve_raw_slots_and_objects(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        stamp = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Stamp, Rect=Array([10, 10, 60, 40]), P=page.obj))
        link = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array([10, 50, 60, 70]), P=page.obj))
        n1, pop1 = _make_note(pdf, page.obj, [72, 700, 92, 720], "Slot 2 note", "Alice", with_ap=True, with_popup=True)
        n2, _ = _make_note(pdf, page.obj, [140, 700, 160, 720], "Slot 4 note", "Bob")
        named, _ = _make_note(pdf, page.obj, [210, 700, 230, 720], "Named control", "Carol", nm="keep-named-control")
        page.obj["/Annots"] = Array([stamp, link, n1, pop1, n2, named])
        pdf.save(source)

    orig_sha = _sha(source)
    xfdf = tmp_path / "orig.xfdf"
    exp = export_xfdf({"path": str(source), "output_path": str(xfdf)})
    assert exp["exportedCount"] == 3
    assert exp["unsupportedCount"] == 1  # /Stamp (Popup/Link skipped in export)

    pid_slot2 = _parent_id_at_slot(source, 0, 2)
    status_pdf = tmp_path / "status.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": pid_slot2, "status": "Rejected",
        "author": "Reviewer 1", "expected_sha256": orig_sha,
    })

    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(status_pdf), "xfdf_path": str(xfdf), "output_path": str(imp1), "strict": False})
    assert r1["importedCount"] == 0
    assert r1["skippedDuplicatesCount"] == 3

    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_path": str(xfdf), "output_path": str(imp2), "strict": False})
    assert r2["importedCount"] == 0

    with pikepdf.open(imp2) as pdf:
        annots = pdf.pages[0].obj["/Annots"]
        assert len(annots) == 7
        assert "/NM" not in annots[0]  # /Stamp untouched
        assert "/NM" not in annots[1]  # /Link untouched
        assert "/NM" not in annots[3]  # /Popup untouched
        assert str(annots[5]["/NM"]) == "keep-named-control"
        assert str(annots[2]["/NM"]).startswith("lpdf-")
        assert str(annots[4]["/NM"]).startswith("lpdf-")
        assert annots[2]["/Popup"].objgen == annots[3].objgen
        assert "/AP" in annots[2]
        assert annots[6]["/IRT"].objgen == annots[2].objgen
    assert _sha(source) == orig_sha


@pytest.mark.parametrize("cross_page", [False, True])
def test_refuses_shared_unnamed_sibling_without_writing_output(tmp_path: Path, cross_page: bool):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page()
        p1 = pdf.add_blank_page()
        n0, _ = _make_note(pdf, p0.obj, [72, 700, 92, 720], "Selected note", "Alice")
        shared, _ = _make_note(pdf, p0.obj, [140, 700, 160, 720], "Shared unnamed sibling", "Bob")
        if cross_page:
            p0.obj["/Annots"] = Array([n0, shared])
            p1.obj["/Annots"] = Array([shared])
        else:
            p0.obj["/Annots"] = Array([n0, shared, shared])
        pdf.save(source)

    orig_sha = _sha(source)
    out = tmp_path / "refused.pdf"
    with pytest.raises(CommentStatusRefusal, match="STATUS_IDENTITY_CONFLICT"):
        set_comment_status_copy({
            "path": str(source), "output_path": str(out),
            "page_index": 0, "parent_id": _parent_id_at_slot(source, 0, 0),
            "status": "Rejected", "author": "Reviewer 1", "expected_sha256": orig_sha,
        })
    assert not out.exists()
    assert _sha(source) == orig_sha


def test_refuses_colliding_synthesized_sibling_name_without_writing_output(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        n0, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "Selected note", "Alice")
        n1, _ = _make_note(pdf, page.obj, [140, 700, 160, 720], "Unnamed sibling", "Bob")
        n2, _ = _make_note(pdf, page.obj, [210, 700, 230, 720], "Colliding decoy", "Carol", nm="placeholder")
        page.obj["/Annots"] = Array([n0, n1, n2])
        pdf.save(source)

    # First compute n1's synthesized name against a stable source, then write n2 with that exact name.
    # Because setting n2.NM changes the digest, re-check with a fixed digest loop? No — easier:
    # monkeypatch _stable_nm inside xfdf_exchange for deterministic collision verification.
    from workpaper_engine import xfdf_exchange
    orig_fn = xfdf_exchange._stable_nm
    orig_sha = _sha(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj["/Annots"][2]["/NM"] = "collision-target"
        pdf.save(source)
    orig_sha = _sha(source)
    out = tmp_path / "refused.pdf"

    xfdf_exchange._stable_nm = lambda d, p, s, o: "collision-target" if (p, s) == (0, 1) else orig_fn(d, p, s, o)
    try:
        with pytest.raises(CommentStatusRefusal, match="STATUS_IDENTITY_CONFLICT"):
            set_comment_status_copy({
                "path": str(source), "output_path": str(out),
                "page_index": 0, "parent_id": _parent_id_at_slot(source, 0, 0),
                "status": "Rejected", "author": "Reviewer 1", "expected_sha256": orig_sha,
            })
    finally:
        xfdf_exchange._stable_nm = orig_fn
    assert not out.exists()
    assert _sha(source) == orig_sha


def test_changed_payload_on_preserved_unnamed_sibling_refused(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        n0, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "First note", "Alice")
        n1, _ = _make_note(pdf, page.obj, [140, 700, 160, 720], "Original sibling text", "Bob")
        page.obj["/Annots"] = Array([n0, n1])
        pdf.save(source)

    xfdf = tmp_path / "orig.xfdf"
    export_xfdf({"path": str(source), "output_path": str(xfdf)})
    status_pdf = tmp_path / "status.pdf"
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_pdf),
        "page_index": 0, "parent_id": _parent_id_at_slot(source, 0, 0),
        "status": "Rejected", "author": "Reviewer 1", "expected_sha256": _sha(source),
    })

    # Tamper with sibling's <contents>
    tree = etree.parse(str(xfdf))
    annots_el = tree.getroot().find(f"{{{XFDF_NS}}}annots")
    annots_el[1].find(f"{{{XFDF_NS}}}contents").text = "Tampered sibling text"
    tampered = tmp_path / "tampered.xfdf"
    tree.write(str(tampered), xml_declaration=True, encoding="UTF-8")

    st_sha = _sha(status_pdf)
    t_sha = _sha(tampered)
    out = tmp_path / "refused.pdf"
    with pytest.raises(XfdfRefusal, match="XFDF_IDENTITY_CONFLICT"):
        import_xfdf({"path": str(status_pdf), "xfdf_path": str(tampered), "output_path": str(out)})
    assert not out.exists()
    assert _sha(status_pdf) == st_sha
    assert _sha(tampered) == t_sha


def test_partial_import_preserves_untouched_unnamed_sibling_identity(tmp_path: Path):
    source = tmp_path / "source.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        n0, _ = _make_note(pdf, page.obj, [72, 700, 92, 720], "First unnamed", "Alice")
        n1, _ = _make_note(pdf, page.obj, [140, 700, 160, 720], "Second unnamed", "Bob")
        page.obj["/Annots"] = Array([n0, n1])
        pdf.save(source)

    full_xfdf = tmp_path / "full.xfdf"
    export_xfdf({"path": str(source), "output_path": str(full_xfdf)})

    partial_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<xfdf xmlns="{XFDF_NS}">
  <annots>
    <text page="0" name="extra-new-note" rect="220,700,240,720" title="Carol">
      <contents>Added note</contents>
    </text>
  </annots>
</xfdf>'''
    after_partial = tmp_path / "after_partial.pdf"
    r1 = import_xfdf({"path": str(source), "xfdf_xml": partial_xml, "output_path": str(after_partial)})
    assert r1["importedCount"] == 1

    replayed = tmp_path / "replayed.pdf"
    r2 = import_xfdf({"path": str(after_partial), "xfdf_path": str(full_xfdf), "output_path": str(replayed)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 2
    with pikepdf.open(replayed) as pdf:
        assert len(pdf.pages[0].obj["/Annots"]) == 3
