"""Synthetic binders for the iPad Footing Exceptions panel.

Usage: engine/.venv/bin/python ipad/Tests/make_footing_fixture.py <output-directory>

Everything above `make` is standard library only, so the input contract can be
checked with `python3 -m unittest ipad.Tests.test_footing_fixture` and nothing
installed. PDF generation needs pikepdf and the existing engine, and imports
them inside `make`. The data is invented; no client information is used.

Contract the iPad tests rely on (physical page numbers are 1-based):
  * pg_target sits at physical page 3 although its source index is 0, has the
    Reviewed status, one follow-up and a $250.00 finding (fx_1).
  * Physical pages 1 and 3 share the displayed label T.
  * pg_deleted is gone. Its finding (fx_2) records former page 2 / B, and the
    current page 2 has that same number and label under a different ID.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

PAYLOAD_NAME = "workpaper.session.json"
PAGE_SIZE = (612, 792)
#: Native PDF page labels for physical pages 1 to 4.
PAGE_LABELS = ("T", "B", "T", "D")

TARGET_ID = "pg_target"
DELETED_ID = "pg_deleted"
CURRENT_TWO_ID = "pg_current_two"
TARGET_PHYSICAL_PAGE = 3
TARGET_SOURCE_INDEX = 0
TARGET_FINDING_ID = "fx_1"
REMOVED_FINDING_ID = "fx_2"

#: variant -> file name in the app's Documents folder.
FILENAMES = {
    "valid": "ledgerpdf-footing-test.pdf",
    "empty": "ledgerpdf-footing-empty.pdf",
    "omitted": "ledgerpdf-footing-omitted.pdf",
    "corrupt": "ledgerpdf-footing-corrupt.pdf",
    "fallback": "ledgerpdf-footing-fallback.pdf",
    "conflict": "ledgerpdf-footing-conflict.pdf",
    "geometry": "ledgerpdf-footing-geometry.pdf",
    "short-map": "ledgerpdf-footing-short-map.pdf",
    "duplicate-id": "ledgerpdf-footing-duplicate-id.pdf",
    "empty-id": "ledgerpdf-footing-empty-id.pdf",
    "noncanonical": "ledgerpdf-footing-noncanonical.pdf",
    "ordinary": "ledgerpdf-footing-ordinary.pdf",
}

#: variant -> (document anchor, page anchor). Kinds: valid, truncated,
#: bad_hash, other_session, absent. `geometry` also rotates a page after writing.
CARRIER_PLAN = {
    "valid": ("valid", "valid"),
    "empty": ("valid", "valid"),
    "omitted": ("valid", "valid"),
    "corrupt": ("truncated", "bad_hash"),
    "fallback": ("truncated", "valid"),
    "conflict": ("valid", "other_session"),
    "geometry": ("valid", "valid"),
    "short-map": ("valid", "valid"),
    "duplicate-id": ("valid", "valid"),
    "empty-id": ("valid", "valid"),
    "noncanonical": ("noncanonical", "noncanonical"),
    "ordinary": ("absent", "absent"),
}


for variant in ("duplicate-open", "plain", "plain-size-mismatch", "size-absent", "size-negative", "size-mismatch", "size-string",
                "array-filter", "decode-params"):
    FILENAMES[variant] = f"ledgerpdf-footing-{variant}.pdf"
    CARRIER_PLAN[variant] = ("valid", "valid")


PAGE_IDENTITY_CARRIER_PLAN = {
    "same-size-swap": ("valid", "valid"),
    "same-size-swap-empty": ("valid", "valid"),
    "missing-stamp": ("valid", "valid"),
    "nonstring-stamp": ("valid", "valid"),
    "foreign-stamp": ("valid", "valid"),
    "duplicate-stamp": ("valid", "valid"),
    "insert-page": ("valid", "valid"),
    "delete-page": ("valid", "valid"),
    "legacy-no-token": ("legacy", "legacy"),
    "legacy-no-token-empty": ("legacy", "legacy"),
    "token-conflict": ("valid", "other_token"),
    "evidence-conflict": ("valid", "other_evidence"),
    "future-format": ("valid", "valid"),
    "only-document": ("valid", "absent"),
    "only-page": ("absent", "valid"),
}
for variant, carriers in PAGE_IDENTITY_CARRIER_PLAN.items():
    FILENAMES[variant] = f"ledgerpdf-footing-{variant}.pdf"
    CARRIER_PLAN[variant] = carriers


def _pages() -> list[dict]:
    # Array position is the physical page. `index` is the source page and is
    # deliberately different for the target.
    return [
        {"id": "pg_front", "source": "src_1", "index": 1, "rotate": 0,
         "w": 612.0, "h": 792.0, "sourceLabel": "T"},
        {"id": CURRENT_TWO_ID, "source": "src_1", "index": 2, "rotate": 0,
         "w": 612.0, "h": 792.0, "sourceLabel": "B"},
        {"id": TARGET_ID, "source": "src_1", "index": TARGET_SOURCE_INDEX, "rotate": 0,
         "w": 612.0, "h": 792.0, "sourceLabel": "T"},
        {"id": "pg_tail", "source": "src_1", "index": 3, "rotate": 0,
         "w": 612.0, "h": 792.0, "sourceLabel": "D"},
    ]


def _findings(target_detail: str) -> list[dict]:
    return [
        {
            "actor": "human",
            "author": "Zoë 同",
            "created": "2026-03-02T15:04:05.250Z",
            "detail": target_detail,
            "followUps": [{
                "actor": "human",
                "at": "2026-03-03T09:00:00.000Z",
                "by": "ZR",
                "reason": "Asked the client for the invoice behind the $250.00 difference.",
            }],
            "id": TARGET_FINDING_ID,
            "page": TARGET_ID,
        },
        {
            "actor": "agent",
            "author": "",
            "created": "2026-03-01T10:00:00.000Z",
            "detail": "Former schedule did not foot. Difference $75.00.",
            "followUps": [],
            "id": REMOVED_FINDING_ID,
            "page": DELETED_ID,
            "removedPage": {"pageNumber": 2, "label": "B"},
            "run": "run_1",
        },
    ]


TARGET_DETAIL = ("Schedule B does not foot: lines add to $4,750.00, page states "
                 "$5,000.00. Difference $250.00.")


def build_session(variant: str = "valid") -> dict | None:
    """The editable session as the desktop writer would hand it to the engine."""
    if variant == "ordinary":
        return None
    session: dict = {
        "formatVersion": 13,
        "seq": 12,
        "reviewer": "ZR",
        "sources": [{"id": "src_1", "path": "synthetic-source.pdf", "name": "synthetic-source.pdf",
                     "nPages": 4, "kind": "pdf", "outline": []}],
        "pages": _pages(),
        "statuses": {TARGET_ID: {"status": "reviewed", "by": "ZR", "at": "2026-03-03T09:00:00.000Z"}},
    }
    if variant == "short-map":
        session["pages"].pop()
    elif variant in ("duplicate-id", "duplicate-open"):
        session["pages"][1]["id"] = session["pages"][0]["id"]
    elif variant == "empty-id":
        session["pages"][0]["id"] = ""
    if variant == "future-format":
        session["formatVersion"] = 14
    if variant in ("empty", "short-map", "duplicate-id", "empty-id", "noncanonical",
                   "same-size-swap-empty", "legacy-no-token-empty", "evidence-conflict"):
        session["footingExceptions"] = []
    elif variant != "omitted":
        session["footingExceptions"] = _findings(TARGET_DETAIL)
    return session


def build_other_session() -> dict:
    """A second, individually valid session whose finding text differs."""
    session = build_session("valid")
    assert session is not None
    session["footingExceptions"] = _findings(TARGET_DETAIL.replace("$250.00", "$205.00"))
    return session


def canonical_body(session: dict) -> bytes:
    """Python's compact, sorted, ASCII-escaped session: the checksummed bytes."""
    return json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")


def page_geometry_spelling(page_count: int = len(PAGE_LABELS)) -> list[str]:
    """The exact per-page text the writer hashes, for the fixture's blank pages."""
    width, height = PAGE_SIZE
    box = f"[0.0,0.0,{float(width)},{float(height)}]"
    return [f'{{"crop":{box},"i":{i},"media":{box},"rotate":0}}' for i in range(page_count)]


def page_geometry_sha256(page_count: int = len(PAGE_LABELS)) -> str:
    digest = hashlib.sha256()
    for line in page_geometry_spelling(page_count):
        digest.update(line.encode("utf-8"))
    return digest.hexdigest()


def envelope_bytes(session: dict, geometry_sha256: str) -> bytes:
    """The writer's envelope shape, without the PDF libraries."""
    body = canonical_body(session)
    envelope = {
        "wpt_session_version": 1,
        "written_by": "ledgerpdf/fixture",
        "payload_sha256": hashlib.sha256(body).hexdigest(),
        "binder_fingerprint": {"algo": "page-geometry-v1", "sha256": geometry_sha256},
        "session": session,
    }
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")


# ------------------------------------------------------------------ PDF output


def _truncated(data: bytes) -> bytes:
    return data[: len(data) // 2]


def _bad_hash(data: bytes) -> bytes:
    envelope = json.loads(data.decode("utf-8"))
    envelope["payload_sha256"] = "0" * 64
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _noncanonical_checksum(data: bytes) -> bytes:
    envelope = json.loads(data)
    spaced_session = json.dumps(envelope["session"], sort_keys=True).encode()
    envelope["payload_sha256"] = hashlib.sha256(spaced_session).hexdigest()
    return json.dumps(envelope, sort_keys=True).encode()


def make(directory: Path) -> dict[str, Path]:
    """Write every variant into `directory`. Needs pikepdf and the engine."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, NumberTree, String

    engine = Path(__file__).resolve().parents[2] / "engine"
    sys.path.insert(0, str(engine))
    from workpaper_engine import session_store

    directory.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    def blank_pdf() -> "pikepdf.Pdf":
        pdf = pikepdf.new()
        for number in range(len(PAGE_LABELS)):
            page = pdf.add_blank_page(page_size=PAGE_SIZE)
            font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1,
                                                BaseFont=Name.Helvetica))
            page.obj["/Resources"] = Dictionary(Font=Dictionary(F1=font))
            page.obj["/Contents"] = pdf.make_stream(
                f"BT /F1 24 Tf 72 700 Td (Synthetic page {number + 1}) Tj ET".encode("ascii"))
        labels = NumberTree.new(pdf)
        pdf.Root.PageLabels = labels.obj
        for index, label in enumerate(PAGE_LABELS):
            labels[index] = Dictionary(P=String(label))
        return pdf

    def anchor(pdf: "pikepdf.Pdf", data: bytes, owner: "pikepdf.Object", named: bool) -> None:
        spec = session_store._new_spec(pdf, data)
        if named:
            pdf.attachments[PAYLOAD_NAME] = spec
            session_store._append_af(pdf, owner, pdf.attachments[PAYLOAD_NAME].obj)
        else:
            session_store._append_af(pdf, owner, spec.obj)

    for variant, filename in FILENAMES.items():
        pdf = blank_pdf()
        session = build_session(variant)
        document_kind, page_kind = CARRIER_PLAN[variant]
        if session is not None:
            assert page_geometry_sha256() == session_store.page_geometry_fingerprint(pdf)
            if (document_kind, page_kind) == ("valid", "valid"):
                session_store.embed_session(pdf, session)  # the real writer
            else:
                # The two independently damaged anchors still belong to one
                # physical binder. Mirror the writer's page stamps on both.
                # Match the writer's 32 hex digits, with a stable namespace per fixture.
                token = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:32]
                session_store.stamp_page_ids(pdf, [page["id"] for page in session["pages"]], token)
                good = session_store._envelope_bytes(session, pdf, token)
                other = session_store._envelope_bytes(build_other_session(), pdf, token)
                data = {"valid": good, "truncated": _truncated(good), "bad_hash": _bad_hash(good),
                        "other_session": other, "noncanonical": _noncanonical_checksum(good)}
                kinds = (document_kind, page_kind)
                if "legacy" in kinds:
                    envelope = json.loads(good)
                    del envelope["page_token"]
                    data["legacy"] = canonical_body(envelope)
                    session_store.stamp_page_ids(pdf, None)
                if "other_token" in kinds:
                    envelope = json.loads(good)
                    envelope["page_token"] = "f" * 32
                    assert envelope["page_token"] != token
                    data["other_token"] = canonical_body(envelope)
                if "other_evidence" in kinds:
                    envelope = json.loads(good)
                    envelope["evidence_text_v1"] = {TARGET_ID: "1" * 64}
                    data["other_evidence"] = canonical_body(envelope)
                if document_kind != "absent":
                    anchor(pdf, data[document_kind], pdf.Root, named=True)
                if page_kind != "absent":
                    anchor(pdf, data[page_kind], pdf.pages[0].obj, named=False)
        if variant == "geometry":
            pdf.pages[1].obj["/Rotate"] = 90  # after writing: the layout moved underneath
        if variant in ("same-size-swap", "same-size-swap-empty"):
            target_page = pdf.pages[2]
            del pdf.pages[2]
            pdf.pages.insert(1, target_page)
            assert str(pdf.pages[1].obj.WPT_Page).endswith(f":{TARGET_ID}")
            assert page_geometry_sha256() == session_store.page_geometry_fingerprint(pdf)
        elif variant == "missing-stamp":
            del pdf.pages[3].obj["/WPT_Page"]
        elif variant == "nonstring-stamp":
            pdf.pages[3].obj["/WPT_Page"] = Name("/not-a-string")
        elif variant == "foreign-stamp":
            original = str(pdf.pages[3].obj.WPT_Page)
            foreign_token = "f" * 32
            assert not original.startswith(foreign_token + ":")
            pdf.pages[3].obj["/WPT_Page"] = String(f"{foreign_token}:{original.split(':', 1)[1]}")
        elif variant == "duplicate-stamp":
            pdf.pages[3].obj["/WPT_Page"] = pdf.pages[2].obj.WPT_Page
        elif variant == "insert-page":
            pdf.add_blank_page(page_size=PAGE_SIZE)
        elif variant == "delete-page":
            del pdf.pages[3]
        target = directory / filename
        if variant.startswith("size-") or variant in ("array-filter", "decode-params", "plain-size-mismatch"):
            import zlib
            for spec in (pdf.attachments[PAYLOAD_NAME].obj, pdf.pages[0].obj.AF[0]):
                stream = spec.EF.F
                if variant == "size-absent":
                    del stream.Params["/Size"]
                elif variant == "size-negative":
                    stream.Params.Size = -1
                elif variant in ("size-mismatch", "plain-size-mismatch"):
                    stream.Params.Size = int(stream.Params.Size) + 1
                elif variant == "size-string":
                    stream.Params.Size = String("invalid")
                else:
                    compressed = zlib.compress(stream.read_bytes())
                    stream.write(compressed, filter=Array([Name.FlateDecode]) if variant == "array-filter"
                                 else Name.FlateDecode, decode_parms=Dictionary() if variant == "decode-params" else None)
        pdf.save(target, compress_streams=variant not in ("plain", "plain-size-mismatch"))
        pdf.close()
        if variant == "array-filter":
            # qpdf normalizes a singleton filter array when saving. Restore the
            # equivalent legal spelling in the two file streams without moving offsets.
            content = target.read_bytes()
            scalar = b"/Filter /FlateDecode /Params"
            array = b"/Filter[/FlateDecode]/Params"
            assert len(scalar) == len(array) and content.count(scalar) == 2
            target.write_bytes(content.replace(scalar, array))
        written[variant] = target

    with pikepdf.open(written["valid"]) as reopened:
        assert reopened.attachments[PAYLOAD_NAME].obj.EF.F.Filter == Name.FlateDecode
        result = session_store.read_session(reopened)
        if not (result.get("found") and result.get("payload_intact") and result.get("geometry_matches")):
            raise RuntimeError(f"fixture did not round-trip through the engine: {result}")
    for name in ("plain", "plain-size-mismatch"):
        with pikepdf.open(written[name]) as reopened:
            for spec in (reopened.attachments[PAYLOAD_NAME].obj, reopened.pages[0].obj.AF[0]):
                assert "/Filter" not in spec.EF.F
    return written


if __name__ == "__main__":
    for name, path in make(Path(sys.argv[1])).items():
        print(f"{name}: {path}")
