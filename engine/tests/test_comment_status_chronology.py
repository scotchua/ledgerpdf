"""Review status selection on saved PDFs after out-of-order imports."""

from pathlib import Path

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine import comment_status_copy
from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
from workpaper_engine.xfdf_exchange import import_xfdf


def _make_pdf(path: Path) -> None:
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        parent = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 700, 120, 720]),
            NM="decision-parent",
            P=page.obj,
        ))
        page.obj["/Annots"] = Array([parent])
        pdf.save(path)


def _decisions_xfdf(decisions: list[tuple[str, str | None]]) -> str:
    root = etree.Element("xfdf", nsmap={None: "http://ns.adobe.com/xfdf/"})
    annots = etree.SubElement(root, "annots")
    for index, (state, date) in enumerate(decisions):
        reply = etree.SubElement(
            annots, "text", page="0", name=f"decision-{index}", rect="100,700,120,720",
            inreplyto="decision-parent", replyType="reply", statemodel="Review", state=state,
        )
        if date is not None:
            reply.set("date", date)
    return etree.tostring(root, encoding="unicode")


def _assert_imported_latest(tmp_path, decisions, latest):
    original = tmp_path / "original.pdf"
    imported = tmp_path / "imported.pdf"
    _make_pdf(original)
    import_xfdf({
        "path": str(original), "xfdf_xml": _decisions_xfdf(decisions), "output_path": str(imported),
    })
    result = read_comment_statuses({"path": str(imported)})
    assert [(row["state"], row["date"]) for row in result["historyByParent"]["decision-parent"]] == [
        (state, date or "") for state, date in decisions
    ]
    assert result["latestStatusByParent"] == {"decision-parent": latest}


def test_older_import_cannot_displace_newer_native_decision(tmp_path, monkeypatch):
    original = tmp_path / "original.pdf"
    current = tmp_path / "current.pdf"
    imported = tmp_path / "imported.pdf"
    replayed = tmp_path / "replayed.pdf"
    _make_pdf(original)
    original_bytes = original.read_bytes()

    native_date = "D:20261220100000Z"
    monkeypatch.setattr(comment_status_copy, "_pdf_date_now", lambda: native_date)
    set_comment_status_copy({
        "path": str(original), "output_path": str(current), "page_index": 0,
        "parent_name": "decision-parent", "status": "Completed", "author": "Reviewer",
    })
    current_bytes = current.read_bytes()
    older_date = "D:20261220113000+02'00'"
    xfdf = _decisions_xfdf([("Rejected", older_date)])
    assert import_xfdf({
        "path": str(current), "xfdf_xml": xfdf, "output_path": str(imported),
    })["importedCount"] == 1
    imported_bytes = imported.read_bytes()
    assert import_xfdf({
        "path": str(imported), "xfdf_xml": xfdf, "output_path": str(replayed),
    })["skippedDuplicatesCount"] == 1

    for output in (imported, replayed):
        statuses = read_comment_statuses({"path": str(output)})
        history = statuses["historyByParent"]["decision-parent"]
        assert [(row["slot"], row["state"], row["date"]) for row in history] == [
            (1, "Completed", native_date), (2, "Rejected", older_date),
        ]
        assert [row["parentSlot"] for row in history] == [0, 0]
        assert statuses["latestStatusByParent"] == {"decision-parent": "Completed"}
    assert original.read_bytes() == original_bytes
    assert current.read_bytes() == current_bytes
    assert imported.read_bytes() == imported_bytes


@pytest.mark.parametrize(
    ("decisions", "latest"),
    [
        ([("Accepted", "D:20261220013000-03'30'"), ("Rejected", "D:20261220045000Z")],
         "Accepted"),
        ([("Accepted", "D:20261220013000-03'30"), ("Completed", "D:20261220050000Z")],
         "Completed"),
        ([("Accepted", "D:20261220050000Z"), ("Completed", "D:20261220013000-03'30")],
         "Completed"),
        ([("Accepted", "D:20261220150000-0200"), ("Completed", "20261220165959")],
         "Accepted"),
        ([("Accepted", "D:202612"), ("Rejected", "D:20261130235959Z")], "Accepted"),
        ([("Accepted", "D:20261220000001Z"), ("Rejected", "D:20261220")], "Accepted"),
        ([("Accepted", None), ("Rejected", "bad date")], "Rejected"),
        ([("Accepted", "D:00010101000000+23'59'"), ("Rejected", None)], "Accepted"),
        ([("Accepted", "D:99991231235959-23'59'"), ("Rejected", "D:99991231235959Z")],
         "Accepted"),
        ([("Accepted", "D:20261220000000Z"), ("Rejected", "D:20261220")], "Rejected"),
        ([("Accepted", "D:20261220000000Z"), ("Rejected", "D:20261220010000+01")], "Rejected"),
    ],
    ids=[
        "negative-offset", "same-instant-tie", "same-instant-tie-reversed", "unmarked-zone", "partial-month",
        "partial-day", "no-usable-dates", "earliest-supported-year",
        "latest-supported-year", "partial-date-tie", "hours-only-offset",
    ],
)
def test_latest_status_with_pdf_date_variations(tmp_path, decisions, latest):
    _assert_imported_latest(tmp_path, decisions, latest)


@pytest.mark.parametrize(
    ("newer", "older"),
    [
        ("D:20261219120000Z00'00'", "D:20261219030000-08'00'"),
        ("D:20261219120000-08'", "D:20261219193000Z"),
        ("D:20261219120000Z \t\n", "D:20261219115959Z"),
        ("D:20261219120000Z00'00'  ", "D:20261219115959Z"),
    ],
    ids=["zero-offset-after-z", "apostrophe-after-hours", "trailing-whitespace", "combined"],
)
def test_compatible_pdf_dates_select_latest_after_import(tmp_path, newer, older):
    _assert_imported_latest(tmp_path, [("Accepted", newer), ("Rejected", older)], "Accepted")


@pytest.mark.parametrize(
    "date",
    [None, "bad date", "D:20261301", "D:20260229", "D:2026122010203",
     "D:20261221102030+24'00'", "D:20261221102030+00'60'", "D:20261221102030Zextra",
     "D:20261221102030-24' ", "D:20261221102030Z01'00'", "D:20261221102030Z00'01'"],
)
def test_unusable_date_cannot_displace_dated_status(tmp_path, date):
    _assert_imported_latest(
        tmp_path, [("Accepted", "D:20261220102030Z"), ("Rejected", date)], "Accepted",
    )


def test_numeric_pdf_date_is_unusable_but_preserved_in_history(tmp_path):
    original = tmp_path / "original.pdf"
    imported = tmp_path / "imported.pdf"
    malformed = tmp_path / "malformed.pdf"
    _make_pdf(original)
    import_xfdf({
        "path": str(original), "output_path": str(imported),
        "xfdf_xml": _decisions_xfdf([("Accepted", "D:20261220102030Z"), ("Rejected", None)]),
    })
    with pikepdf.open(imported) as pdf:
        pdf.pages[0].Annots[2].M = 9999
        pdf.save(malformed)

    result = read_comment_statuses({"path": str(malformed)})
    assert result["historyByParent"]["decision-parent"][1]["date"] == "9999"
    assert result["latestStatusByParent"] == {"decision-parent": "Accepted"}
