"""Synthetic internal exception workbook; no client content or filesystem writes."""
from __future__ import annotations

import base64
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import subprocess
import sys
from zipfile import ZipFile
from xml.etree import ElementTree

import openpyxl
import pytest

from workpaper_engine.exception_register import (
    exception_register_preview, exception_register_workbook,
)


def fixture() -> dict:
    return {"exceptions": [
        {"id": "ex-$250", "location": "current", "pageNumber": 4,
         "pageLabel": "同", "detail": "Open $250 difference; =not a formula",
         "created": "2026-12-03T01:02:03Z", "actor": "agent", "author": None,
         "followUps": [
             {"reason": "@follow-up stays open", "by": "AB",
              "at": "2026-12-03T02:03:04.120Z", "actor": "human"},
             {"reason": "https://example.invalid/just-text", "by": "Agent",
              "at": "2026-12-03T03:04:05Z", "actor": "agent"},
         ]},
        {"id": "ex-removed", "location": "removed", "pageNumber": 4,
         "pageLabel": "", "detail": "-125.00 was recorded before page removal",
         "created": "2026-12-03T04:05:06Z", "actor": "human", "author": "RÉ",
         "followUps": [
             {"reason": "+saved follow-up #VALUE!", "by": "RÉ",
              "at": "2026-12-03T05:06:07Z", "actor": "human"},
         ]},
        {"id": "ex-unknown", "location": "unavailable", "pageNumber": None,
         "pageLabel": None, "detail": "Unknown former location; still open",
         "created": "2026-12-03T06:07:08Z", "actor": "agent", "author": "Agent",
         "followUps": []},
    ]}


def preview(register: dict) -> dict:
    return exception_register_preview({"cmd": "exception_register_preview", "register": register})


def workbook(register: dict, token: str) -> dict:
    return exception_register_workbook({"cmd": "exception_register_workbook",
                                        "register": register, "previewId": token})


def xml_rows(data: bytes, name: str) -> list[list]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read(name))
    result = []
    for row in root.findall(f"{ns}sheetData/{ns}row"):
        values = []
        for cell in row.findall(f"{ns}c"):
            if cell.attrib.get("t") == "inlineStr":
                node = cell.find(f"{ns}is/{ns}t")
                values.append("" if node is None else node.text or "")
            else:
                node = cell.find(f"{ns}v")
                values.append(None if node is None else int(node.text))
        result.append(values)
    return result


def test_exact_register_counts_literal_cells_and_same_digest_for_same_plan():
    plan = fixture()
    before = deepcopy(plan)
    first = preview(plan)
    assert first == {"previewId": first["previewId"], "exceptionCount": 3,
                     "followUpCount": 3}
    assert len(first["previewId"]) == 64
    result = workbook(plan, first["previewId"])
    repeated = workbook(plan, first["previewId"])
    assert plan == before and result == repeated
    data = base64.b64decode(result["workbookBase64"], validate=True)
    assert sha256(data).hexdigest() == result["workbookSha256"] and len(data) < 2_000_000
    assert result["exceptionCount"] == 3 and result["followUpCount"] == 3
    with ZipFile(BytesIO(data)) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert not any("externallink" in name.lower() or "vba" in name.lower() for name in names)
        for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
            sheet = archive.read(name)
            assert b"<f" not in sheet and b"<hyperlink" not in sheet
        assert b"https://example.invalid/just-text" in archive.read("xl/worksheets/sheet2.xml")
        core = ElementTree.fromstring(archive.read("docProps/core.xml"))
        for field in ("created", "modified"):
            assert core.find("{http://purl.org/dc/terms/}" + field).text == "1980-01-01T00:00:00Z"
        assert b"/private/" not in b"".join(archive.read(name) for name in names)

    rows = xml_rows(data, "xl/worksheets/sheet1.xml")
    followups = xml_rows(data, "xl/worksheets/sheet2.xml")
    assert rows[1] == ["ex-$250", "Open", "Current", 4, "Saved", "同",
                       "Open $250 difference; =not a formula", "2026-12-03T01:02:03Z",
                       None, "Agent", 2]
    assert rows[2][0:7] == ["ex-removed", "Open", "Removed", 4, "Blank", "",
                             "-125.00 was recorded before page removal"]
    assert rows[3][0:7] == ["ex-unknown", "Open", "Unavailable", None,
                             "Unavailable", None, "Unknown former location; still open"]
    assert followups[1] == ["ex-$250", 1, "2026-12-03T02:03:04.120Z",
                            "AB", "Human", "@follow-up stays open"]
    assert followups[2][5] == "https://example.invalid/just-text"
    assert followups[3][0:2] == ["ex-removed", 1]
    opened = openpyxl.load_workbook(BytesIO(data), read_only=False, data_only=False)
    assert opened.sheetnames == ["Open exceptions", "Follow-ups"]
    for sheet in opened.worksheets:
        assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref is not None
    assert opened.worksheets[0]["G2"].data_type == "s"
    assert opened.worksheets[1]["F2"].data_type == "s"
    assert opened.worksheets[1]["F3"].hyperlink is None
    opened.close()


def test_stale_confirmation_rejects_changed_content_order_counts_and_label_state():
    plan = fixture()
    token = preview(plan)["previewId"]
    changes = []
    changed = deepcopy(plan); changed["exceptions"][0]["detail"] += " later"; changes.append(changed)
    changed = deepcopy(plan); changed["exceptions"].reverse(); changes.append(changed)
    changed = deepcopy(plan); changed["exceptions"][1]["pageLabel"] = None; changes.append(changed)
    changed = deepcopy(plan); changed["exceptions"][0]["followUps"].pop(); changes.append(changed)
    changed = deepcopy(plan); changed["exceptions"][0]["followUps"][0]["actor"] = "agent"; changes.append(changed)
    for changed in changes:
        assert preview(changed)["previewId"] != token
        with pytest.raises(ValueError, match="changed"):
            workbook(changed, token)


@pytest.mark.parametrize("mutation,match", [
    (lambda p: p["exceptions"].append(deepcopy(p["exceptions"][0])), "duplicate"),
    (lambda p: p["exceptions"][0].update(location="unavailable"), "unavailable"),
    (lambda p: p["exceptions"][0].update(pageNumber=True), "physical page"),
    (lambda p: p["exceptions"][1].update(pageNumber=None), "physical page"),
    (lambda p: p["exceptions"][0].update(actor="reviewer"), "attribution"),
    (lambda p: p["exceptions"][0].update(created="2026-12-03T30:00:00Z"), "valid UTC"),
    (lambda p: p["exceptions"][0].update(created="2026-12-03T01:02:03-08:00"), "ending Z"),
    (lambda p: p["exceptions"][0].update(detail="Unsafe\x01"), "XML/XLSX"),
    (lambda p: p["exceptions"][0].update(detail="Literal _x0020_ content"), "ambiguous"),
    (lambda p: p["exceptions"][0].update(detail="Literal _x005F_ content"), "ambiguous"),
    (lambda p: p["exceptions"][0].update(detail="😀" * 16_384), "32,767"),
    (lambda p: p["exceptions"][0].update(privatePath="/private/example"), "unsupported fields"),
])
def test_refuses_invalid_or_ambiguous_input_without_silent_loss(mutation, match):
    plan = fixture()
    mutation(plan)
    with pytest.raises(ValueError, match=match):
        preview(plan)


def test_bounded_counts_input_and_empty_register():
    empty = {"exceptions": []}
    with pytest.raises(ValueError, match="1–1,000"):
        preview(empty)
    many = {"exceptions": [deepcopy(fixture()["exceptions"][0]) for _ in range(1_001)]}
    with pytest.raises(ValueError, match="1,000"):
        preview(many)
    many = fixture()
    many["exceptions"][0]["followUps"] = [many["exceptions"][0]["followUps"][0]] * 5_001
    with pytest.raises(ValueError, match="5,000"):
        preview(many)
    huge = fixture()
    huge["exceptions"][0]["followUps"] = [
        {"reason": f"{i:04d}-" + "a" * 500, "by": "AB",
         "at": "2026-12-03T02:03:04Z", "actor": "human"} for i in range(1_100)]
    with pytest.raises(ValueError, match="512 KiB"):
        preview(huge)


def test_public_cli_wraps_path_free_result_and_refuses_extra_path():
    register = fixture()
    request = {"cmd": "exception_register_preview", "register": register}
    process = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
        input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
        capture_output=True, check=True)
    reply = json.loads(process.stdout)
    assert reply["ok"] is True and reply["result"]["exceptionCount"] == 3
    with pytest.raises(ValueError, match="unsupported fields"):
        exception_register_preview({**request, "path": "/private/not-authorized"})
