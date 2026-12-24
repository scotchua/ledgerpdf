"""Section sign-offs survive the native carrier exactly; damage, agents and older labels fail closed."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pikepdf
import pytest

from workpaper_engine import session_store

A = "a" * 64


def _record(record_id="so_5", role="preparer", initials="PR", pages=None, **extra):
    record = {
        "id": record_id, "role": role, "initials": initials, "date": "2026-12-15",
        "at": "2026-12-15T17:00:00.000Z", "actor": "human", "title": "Cash lead",
        "pages": pages or [{"id": "pg_1", "fingerprint": A, "sourceIndex": 0},
                           {"id": "pg_2", "fingerprint": A, "sourceIndex": 1}],
    }
    record.update(extra)
    return record


def _state(version: int = 15):
    # A later preparer sign-off replaces the first after the section changed.
    return {"formatVersion": version, "sources": [], "pages": [{"id": "pg_1"}], "seq": 7,
            "sectionSignoffs": [
                _record(),
                _record("so_6", role="reviewer", initials="RV"),
                _record("so_7", pages=[{"id": "pg_1", "fingerprint": A, "sourceIndex": 0}],
                        supersedes=["so_5"]),
            ]}


def _replace_both(pdf, envelope):
    payload = json.dumps(envelope).encode()
    spec = session_store._new_spec(pdf, payload)
    pdf.attachments[session_store.PAYLOAD_NAME] = spec
    pdf.pages[0].obj.AF = pikepdf.Array([spec.obj])


def test_signoffs_survive_native_save_reopen_with_a_canonical_checksum(tmp_path):
    path = tmp_path / "binder.pdf"
    state = _state()
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
        pdf.save(path)
    with pikepdf.open(path) as reopened:
        result = session_store.read_session(reopened)
        assert result["found"] and result["payload_intact"]
        # Removed pages (pg_2) are valid sign-off history; nothing is dropped.
        assert result["session"] == state
        envelope = json.loads(session_store._read_catalog_attachment(reopened))
        body = json.dumps(state, separators=(",", ":"), sort_keys=True).encode()
        assert envelope["payload_sha256"] == sha256(body).hexdigest()


def test_signoffs_need_format_15_and_the_writer_stops_at_page_crops():
    assert session_store.MAX_SESSION_FORMAT_VERSION == 16
    assert session_store.SECTION_SIGNOFF_FORMAT_VERSION == 15


def _first(change):
    return lambda s: change(s["sectionSignoffs"][0])


@pytest.mark.parametrize("change", [
    lambda s: s.update(formatVersion=14),
    lambda s: s.update(formatVersion=session_store.MAX_SESSION_FORMAT_VERSION + 1),
    lambda s: s.update(sectionSignoffs={}),
    # Only a person signs: no agent actor and no run, whatever the initials.
    _first(lambda r: r.update(actor="agent")),
    _first(lambda r: r.update(run="run_3")),
    _first(lambda r: r.update(note="unexpected")),
    _first(lambda r: r.pop("date")),
    _first(lambda r: r.update(role="partner")),
    _first(lambda r: r.update(initials="")),
    _first(lambda r: r.update(initials="1AB")),
    _first(lambda r: r.update(initials="ABCDEFGHIJKLM")),
    _first(lambda r: r.update(date="2026-02-30")),
    _first(lambda r: r.update(date="2026-12-15T00:00:00Z")),
    _first(lambda r: r.update(at="2026-12-15T17:00:00+00:00")),
    _first(lambda r: r.update(title="")),
    _first(lambda r: r.update(title="x" * 241)),
    _first(lambda r: r.update(id="sig_5")),
    _first(lambda r: r.update(pages=[])),
    _first(lambda r: r["pages"][0].update(fingerprint="XYZ")),
    _first(lambda r: r["pages"][0].update(sourceIndex=0.0)),
    _first(lambda r: r["pages"][0].update(sourceIndex=True)),
    _first(lambda r: r["pages"][0].update(sourceIndex=-1)),
    _first(lambda r: r["pages"][0].update(extra=1)),
    _first(lambda r: r["pages"][0].update(id="pg 1")),
    _first(lambda r: r["pages"].append(dict(r["pages"][0]))),
    _first(lambda r: r.update(supersedes=[])),
    _first(lambda r: r.update(supersedes=[r["id"]])),
    # Duplicate IDs, a reviewer replacing a preparer, or the same record replaced twice.
    lambda s: s["sectionSignoffs"][1].update(id="so_5"),
    lambda s: s["sectionSignoffs"][1].update(supersedes=["so_5"]),
    lambda s: s["sectionSignoffs"].append(_record("so_8", supersedes=["so_5"])),
    lambda s: s["sectionSignoffs"][2].update(supersedes=["so_9"]),
])
def test_native_embedding_refuses_damaged_agent_or_older_labelled_signoffs(change):
    state = _state()
    change(state)
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError):
            session_store.embed_session(pdf, state)
        assert session_store.read_session(pdf)["found"] is False


def test_altered_or_relabelled_payload_is_not_recovered():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, _state())
        original = json.loads(session_store._read_catalog_attachment(pdf))

        # Changed initials without a matching checksum are detected.
        altered = deepcopy(original)
        altered["session"]["sectionSignoffs"][1]["initials"] = "AI"
        _replace_both(pdf, altered)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result

        # A matching checksum does not make an agent-attributed sign-off acceptable.
        forged = deepcopy(original)
        forged["session"]["sectionSignoffs"][1]["actor"] = "agent"
        body = json.dumps(forged["session"], separators=(",", ":"), sort_keys=True).encode()
        forged["payload_sha256"] = sha256(body).hexdigest()
        _replace_both(pdf, forged)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result

        # Relabelled for an older reader with a valid checksum: still refused.
        older = deepcopy(original)
        older["session"]["formatVersion"] = 14
        body = json.dumps(older["session"], separators=(",", ":"), sort_keys=True).encode()
        older["payload_sha256"] = sha256(body).hexdigest()
        _replace_both(pdf, older)
        result = session_store.read_session(pdf)
        assert result["found"] and not result["payload_intact"] and "session" not in result


@pytest.mark.parametrize("version", [8, 14])
def test_unsigned_or_empty_lists_remain_readable_at_earlier_formats(version):
    for state in ({"formatVersion": version, "sources": [], "pages": [{"id": "pg_1"}], "seq": 1},
                  {"formatVersion": version, "sources": [], "pages": [{"id": "pg_1"}], "seq": 1,
                   "sectionSignoffs": []}):
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            session_store.embed_session(pdf, state)
            result = session_store.read_session(pdf)
            assert result["found"] and result["payload_intact"] and result["session"] == state


@pytest.mark.parametrize("initials", ["J", "JD", "J.D.", "M-K", "O'B", "AB C2"])
def test_initials_the_renderer_accepts_are_accepted(initials):
    state = _state()
    state["sectionSignoffs"][0]["initials"] = initials
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
