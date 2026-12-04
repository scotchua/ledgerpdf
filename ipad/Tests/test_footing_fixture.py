"""Input contract of the synthetic Footing Exceptions fixtures (standard library only).

Run from the repository root:
    python3 -m unittest ipad.Tests.test_footing_fixture

This checks the data the native UI tests depend on. It does not replace them:
the iPad ReaderUITests remain the functional acceptance.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

try:
    from . import make_footing_fixture as fixture
except ImportError:  # executed by file path rather than as a package
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "make_footing_fixture", Path(__file__).resolve().parent / "make_footing_fixture.py")
    fixture = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(fixture)


def _session(variant: str = "valid") -> dict:
    session = fixture.build_session(variant)
    assert session is not None
    return session


def _finding(session: dict, finding_id: str) -> dict:
    matches = [item for item in session["footingExceptions"] if item["id"] == finding_id]
    assert len(matches) == 1
    return matches[0]


class LiveTargetTests(unittest.TestCase):
    def test_target_id_maps_uniquely_to_physical_page_three_not_its_source_index(self):
        session = _session()
        positions = [i for i, page in enumerate(session["pages"]) if page["id"] == fixture.TARGET_ID]
        self.assertEqual(positions, [2])
        self.assertEqual(positions[0] + 1, fixture.TARGET_PHYSICAL_PAGE)
        page = session["pages"][positions[0]]
        self.assertEqual(page["index"], fixture.TARGET_SOURCE_INDEX)
        self.assertEqual(page["index"], 0)
        self.assertNotEqual(page["index"], positions[0], "source index must not equal the array position")
        ids = [page["id"] for page in session["pages"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_reviewed_page_retains_the_250_dollar_finding_after_follow_up(self):
        session = _session()
        self.assertEqual(session["statuses"][fixture.TARGET_ID]["status"], "reviewed")
        finding = _finding(session, fixture.TARGET_FINDING_ID)
        self.assertEqual(finding["page"], fixture.TARGET_ID)
        self.assertNotIn("removedPage", finding)
        self.assertIn("$250.00", finding["detail"])
        self.assertEqual(len(finding["followUps"]), 1)
        self.assertTrue(finding["followUps"][0]["reason"].strip())
        self.assertIn("$250.00", finding["followUps"][0]["reason"])

    def test_target_shares_its_displayed_label_with_page_one(self):
        self.assertEqual(fixture.PAGE_LABELS[0], fixture.PAGE_LABELS[2])
        pages = _session()["pages"]
        self.assertEqual(pages[0]["sourceLabel"], pages[2]["sourceLabel"])
        self.assertEqual(len(fixture.PAGE_LABELS), len(pages))


class RemovedFindingTests(unittest.TestCase):
    def test_removed_id_cannot_resolve_to_the_occupied_former_number_and_label(self):
        session = _session()
        finding = _finding(session, fixture.REMOVED_FINDING_ID)
        self.assertEqual(finding["page"], fixture.DELETED_ID)
        self.assertEqual(finding["removedPage"], {"pageNumber": 2, "label": "B"})
        self.assertEqual(finding["followUps"], [])
        live = [page["id"] for page in session["pages"]]
        self.assertNotIn(fixture.DELETED_ID, live)
        # By ID there is nothing to open.
        self.assertEqual([p for p in session["pages"] if p["id"] == finding["page"]], [])
        # The trap: the former number and label are occupied by a different ID.
        former = finding["removedPage"]
        occupant = session["pages"][former["pageNumber"] - 1]
        self.assertEqual(occupant["id"], fixture.CURRENT_TWO_ID)
        self.assertEqual(occupant["sourceLabel"], former["label"])
        self.assertEqual(fixture.PAGE_LABELS[former["pageNumber"] - 1], former["label"])
        self.assertNotEqual(occupant["id"], finding["page"])

    def test_finding_ids_are_unique_and_attribution_pairs_are_consistent(self):
        findings = _session()["footingExceptions"]
        self.assertEqual(len({item["id"] for item in findings}), len(findings))
        for item in findings:
            self.assertEqual(item["actor"] == "agent", "run" in item)


class CanonicalBytesTests(unittest.TestCase):
    def test_session_checksum_is_over_python_compact_sorted_ascii_text(self):
        session = _session()
        body = fixture.canonical_body(session)
        self.assertTrue(all(byte < 0x80 for byte in body), "ensure_ascii must escape non-ASCII")
        self.assertIn(b"Zo\\u00eb \\u540c", body)
        self.assertIn(b'"w":612.0', body)
        self.assertTrue(body.startswith(b'{"footingExceptions":['), "compact, sorted keys")
        self.assertIn(b'"formatVersion":13', body)
        keys = [k for k in json.loads(body)]
        self.assertEqual(keys, sorted(keys))

    def test_envelope_embeds_the_exact_hashed_session_member(self):
        session = _session()
        geometry = fixture.page_geometry_sha256()
        envelope = fixture.envelope_bytes(session, geometry)
        body = fixture.canonical_body(session)
        self.assertIn(b'"session":' + body + b",", envelope)
        parsed = json.loads(envelope)
        self.assertEqual(parsed["payload_sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(parsed["wpt_session_version"], 1)
        self.assertEqual(parsed["binder_fingerprint"], {"algo": "page-geometry-v1", "sha256": geometry})
        # Re-serializing the whole envelope, or the parsed session through a
        # different serializer, is not what the checksum covers.
        self.assertNotEqual(hashlib.sha256(envelope).hexdigest(), parsed["payload_sha256"])
        spaced = json.dumps(session, sort_keys=True).encode("utf-8")
        self.assertNotEqual(hashlib.sha256(spaced).hexdigest(), parsed["payload_sha256"])

    def test_page_geometry_spelling_is_python_float_text_in_sorted_key_order(self):
        lines = fixture.page_geometry_spelling()
        self.assertEqual(len(lines), len(fixture.PAGE_LABELS))
        self.assertEqual(lines[0], '{"crop":[0.0,0.0,612.0,792.0],"i":0,"media":[0.0,0.0,612.0,792.0],"rotate":0}')
        expected = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
        self.assertEqual(fixture.page_geometry_sha256(), expected)
        self.assertNotEqual(fixture.page_geometry_sha256(3), fixture.page_geometry_sha256(4),
                            "the page count is part of the fingerprint")


class VariantContractTests(unittest.TestCase):
    def test_every_variant_has_a_file_name_and_a_carrier_plan(self):
        self.assertEqual(set(fixture.FILENAMES), set(fixture.CARRIER_PLAN))
        self.assertEqual(len(set(fixture.FILENAMES.values())), len(fixture.FILENAMES))

    def test_empty_omitted_and_ordinary_registers(self):
        self.assertEqual(_session("empty")["footingExceptions"], [])
        self.assertNotIn("footingExceptions", _session("omitted"))
        self.assertIsNone(fixture.build_session("ordinary"))
        self.assertEqual(fixture.CARRIER_PLAN["ordinary"], ("absent", "absent"))

    def test_redundant_anchor_plans(self):
        self.assertEqual(fixture.CARRIER_PLAN["fallback"], ("truncated", "valid"))
        self.assertEqual(fixture.CARRIER_PLAN["corrupt"], ("truncated", "bad_hash"))
        self.assertEqual(fixture.CARRIER_PLAN["conflict"], ("valid", "other_session"))

    def test_conflict_pair_is_individually_valid_but_disagrees(self):
        first, second = _session(), fixture.build_other_session()
        self.assertEqual([p["id"] for p in first["pages"]], [p["id"] for p in second["pages"]])
        self.assertNotEqual(first["footingExceptions"], second["footingExceptions"])
        self.assertIn("$205.00", _finding(second, fixture.TARGET_FINDING_ID)["detail"])

    def test_corruption_helpers_break_only_what_they_claim(self):
        data = fixture.envelope_bytes(_session(), fixture.page_geometry_sha256())
        with self.assertRaises(ValueError):
            json.loads(fixture._truncated(data))
        broken = json.loads(fixture._bad_hash(data))
        self.assertEqual(broken["payload_sha256"], "0" * 64)
        self.assertEqual(broken["session"], _session())


def _writer_available() -> bool:
    try:
        import pikepdf  # noqa: F401
        import PIL  # noqa: F401
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))
        from workpaper_engine import session_store  # noqa: F401
    except Exception:
        return False
    return True


@unittest.skipUnless(_writer_available(), "pikepdf and the engine are not installed here")
class RealWriterTests(unittest.TestCase):
    def test_generator_writes_every_variant_through_the_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            written = fixture.make(Path(directory))
            self.assertEqual(set(written), set(fixture.FILENAMES))
            for path in written.values():
                self.assertGreater(path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
