"""Footing dispositions survive the native carrier and older readers fail closed."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pikepdf
import pytest

from workpaper_engine import session_store


def _state(version: int = 14):
    return {"formatVersion": version, "sources": [], "pages": [{"id": "live"}], "seq": 6,
            "footingExceptions": [{
                "id": "fx_4", "page": "live", "detail": "Receipts DOES NOT FOOT. Difference 1,215.00.",
                "tapeId": "tp_3", "actor": "human", "author": "RV", "created": "2026-12-03T00:00:00Z",
                "followUps": [{"reason": "Compared to the printed statement", "by": "AB",
                               "actor": "human", "at": "2026-12-03T01:00:00Z"}],
                "disposition": {"decision": "resolved", "reason": "Stated total was mistyped",
                                "by": "RV", "at": "2026-12-03T02:00:00Z", "actor": "human"},
            }, {
                "id": "fx_5", "page": "live", "detail": "Other DOES NOT FOOT. Difference 250.00.",
                "actor": "human", "created": "2026-12-03T00:30:00Z", "followUps": [],
                "proposals": [{"decision": "waived", "reason": "Looks immaterial", "by": "AI",
                               "at": "2026-12-03T03:00:00Z", "actor": "agent", "run": "run_5"}],
            }]}


def _replace_both(pdf, envelope):
    payload = json.dumps(envelope).encode()
    spec = session_store._new_spec(pdf, payload)
    pdf.attachments[session_store.PAYLOAD_NAME] = spec
    pdf.pages[0].obj.AF = pikepdf.Array([spec.obj])


def test_decision_proposal_and_original_finding_survive_native_save_reopen(tmp_path):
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
        first, second = result["session"]["footingExceptions"]
        assert first["disposition"]["decision"] == "resolved" and first["followUps"] == state["footingExceptions"][0]["followUps"]
        assert "disposition" not in second and second["proposals"][0]["actor"] == "agent"


def test_dispositions_need_format_14_and_the_writer_stops_at_section_signoffs():
    # Format 15 (section sign-offs) is the newest the writer accepts.
    assert session_store.MAX_SESSION_FORMAT_VERSION == 15
    assert session_store.DISPOSITION_FORMAT_VERSION == 14


@pytest.mark.parametrize("change", [
    lambda s: s.update(formatVersion=13),
    lambda s: s.update(formatVersion=session_store.MAX_SESSION_FORMAT_VERSION + 1),
    lambda s: s["footingExceptions"][0]["disposition"].update(actor="agent", run="run_1"),
    lambda s: s["footingExceptions"][0]["disposition"].update(run="run_1"),
    lambda s: s["footingExceptions"][0]["disposition"].update(reason="   "),
    lambda s: s["footingExceptions"][0]["disposition"].update(by=""),
    lambda s: s["footingExceptions"][0]["disposition"].update(decision="dismissed"),
    lambda s: s["footingExceptions"][0]["disposition"].update(note="unexpected"),
    lambda s: s["footingExceptions"][0].update(disposition="resolved"),
    lambda s: s["footingExceptions"][1]["proposals"][0].update(actor="human"),
    lambda s: s["footingExceptions"][1]["proposals"][0].pop("run"),
    lambda s: s["footingExceptions"][1].update(proposals={}),
    # An empty proposal list is damaged in the renderer too.
    lambda s: s["footingExceptions"][1].update(proposals=[]),
    # Dates follow the renderer's strict UTC ISO form, for decisions and proposals alike.
    lambda s: s["footingExceptions"][0]["disposition"].update(at="yesterday"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-02-30T00:00:00Z"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-12-03T02:00:00+00:00"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-12-03T02:00:00"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-12-03 02:00:00Z"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-12-03T24:00:00Z"),
    lambda s: s["footingExceptions"][0]["disposition"].update(at="2026-12-03T02:00:00Z\n"),
    lambda s: s["footingExceptions"][1]["proposals"][0].update(at="2026-13-01T00:00:00Z"),
    lambda s: s["footingExceptions"][1]["proposals"][0].update(at=20261203),
])
def test_native_embedding_refuses_damaged_or_older_labelled_dispositions(change):
    state = _state()
    change(state)
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError):
            session_store.embed_session(pdf, state)
        assert session_store.read_session(pdf)["found"] is False


@pytest.mark.parametrize("stamp", ["2026-12-03T02:00:00.123Z", "2024-02-29T23:59:59Z", "2000-02-29T00:00:00.000Z"])
def test_valid_utc_stamps_the_renderer_writes_are_accepted(stamp):
    state = _state()
    state["footingExceptions"][0]["disposition"]["at"] = stamp
    state["footingExceptions"][1]["proposals"][0]["at"] = stamp
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)


@pytest.mark.parametrize("stamp", ["2100-02-29T00:00:00Z", "2023-02-29T00:00:00Z"])
def test_non_leap_days_are_refused(stamp):
    state = _state()
    state["footingExceptions"][0]["disposition"]["at"] = stamp
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError):
            session_store.embed_session(pdf, state)


def test_altered_or_future_payload_is_not_recovered_as_a_stripped_session():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, _state())
        original = json.loads(session_store._read_catalog_attachment(pdf))

        altered = deepcopy(original)
        altered["session"]["footingExceptions"][0]["disposition"]["decision"] = "waived"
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


@pytest.mark.parametrize("version", [8, 11, 12, 13])
def test_earlier_findings_without_decisions_remain_readable(version):
    state = _state(version)
    for item in state["footingExceptions"]:
        item.pop("disposition", None)
        item.pop("proposals", None)
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
        result = session_store.read_session(pdf)
        assert result["found"] and result["payload_intact"] and result["session"] == state
