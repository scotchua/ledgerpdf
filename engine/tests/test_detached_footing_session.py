"""Detached footing findings survive both native carriers without version confusion."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pikepdf
import pytest

from workpaper_engine import session_store


def _state():
    return {"formatVersion": 11, "sources": [], "pages": [{"id": "live"}], "seq": 5,
            "footingExceptions": [{
                "id": "fx_4", "page": "removed", "removedPage": {"pageNumber": 2, "label": "A"},
                "detail": "$250 remained open", "actor": "human", "created": "2026-12-03T00:00:00Z",
                "followUps": [
                    {"reason": "Requested support", "by": "AB", "actor": "human",
                     "at": "2026-12-03T01:00:00Z"},
                    {"reason": "Retested", "by": "CD", "actor": "human",
                     "at": "2026-12-03T02:00:00Z"},
                ],
            }]}


def _replace_both(pdf, envelope):
    payload = json.dumps(envelope).encode()
    spec = session_store._new_spec(pdf, payload)
    pdf.attachments[session_store.PAYLOAD_NAME] = spec
    pdf.pages[0].obj.AF = pikepdf.Array([spec.obj])


def test_detached_finding_and_followups_survive_native_save_reopen(tmp_path):
    path = tmp_path / "binder.pdf"
    state = _state()
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
        pdf.save(path)
    with pikepdf.open(path) as reopened:
        result = session_store.read_session(reopened)
        assert result["found"] and result["payload_intact"]
        assert result["session"] == state
        assert result["session"]["footingExceptions"][0]["followUps"] == state["footingExceptions"][0]["followUps"]


def test_long_valid_label_and_large_former_physical_position_survive():
    state = _state()
    state["footingExceptions"][0]["removedPage"] = {
        "pageNumber": 100_001, "label": "🌐" * 1024}
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
        assert session_store.read_session(pdf)["session"] == state


@pytest.mark.parametrize("change", [
    lambda s: s.update(formatVersion=10),
    lambda s: s.update(formatVersion=session_store.MAX_SESSION_FORMAT_VERSION + 1),
    lambda s: s["footingExceptions"][0].pop("removedPage"),
    lambda s: s["footingExceptions"][0]["removedPage"].update(label=42),
    lambda s: s["pages"].append({"id": "removed"}),
    lambda s: s.update(pages=[]),
])
def test_native_embedding_refuses_damaged_or_unknown_detached_state(change):
    state = _state()
    change(state)
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError):
            session_store.embed_session(pdf, state)
        assert session_store.read_session(pdf)["found"] is False


def test_checksum_and_unknown_model_fail_closed_after_both_anchors_change():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        state = _state()
        session_store.embed_session(pdf, state)
        original = json.loads(session_store._read_catalog_attachment(pdf))
        altered = deepcopy(original)
        altered["session"]["footingExceptions"][0]["detail"] = "corrupted"
        _replace_both(pdf, altered)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result

        future = deepcopy(original)
        future["session"]["formatVersion"] = session_store.MAX_SESSION_FORMAT_VERSION + 1
        body = json.dumps(future["session"], separators=(",", ":"), sort_keys=True).encode()
        future["payload_sha256"] = sha256(body).hexdigest()
        _replace_both(pdf, future)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result

        future = deepcopy(original)
        future["wpt_session_version"] = 99
        _replace_both(pdf, future)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result


@pytest.mark.parametrize("version", [1, 7, 8, 9, 10])
def test_older_ordinary_sessions_remain_readable(version):
    session = {"formatVersion": version, "sources": [], "pages": [], "seq": 0}
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, session)
        result = session_store.read_session(pdf)
        assert result["found"] and result["payload_intact"] and result["session"] == session
