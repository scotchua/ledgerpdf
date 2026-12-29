"""The editable session, stored inside the binder PDF itself.

Issue #3: the two-file model (a `.wptsession.json` master plus an exported
binder) is replaced by Acrobat parity — one file, one Save, double-click to
reopen. That requires the session to travel inside the binder.

The storage choice is not arbitrary. `spike/CARRIER-SPIKE.md` measured six
candidate locations against seven rewriters and found that **every single-anchor
location has a rewriter that destroys it**: a document-level attachment is lost
when an editor rebuilds the document from its pages, and a page-level one is lost
when the user deletes that page — ordinary editing, not damage. So the session is
written **twice**, at both anchors. Neither failure mode takes out both.

Two concerns are kept separate on purpose:

* **Did the session survive?** `read_session` answers that.
* **Did the pages it describes move underneath it?** `page_geometry_fingerprint`
  answers that, and it is the one that matters for a record. macOS Preview
  flattened `/Rotate 90` to `0` and moved annotation rects (`spike/README.md`
  §4). A session that survives that rewrite intact is still describing mark
  positions that no longer render where the preparer put them — which is worse
  than losing it, because the binder reopens looking correct.
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import io
import json
import math
import os
import re
import secrets
import tempfile
from pathlib import Path
import zlib

import pikepdf
from PIL import Image
from pikepdf import Array, Name, String

from . import __version__
from .geometry import is_page_crop, rect_within, turn_rect, uncrop_page_object
from .graphic_stamps import normalized_graphic_state

PAYLOAD_NAME = "workpaper.session.json"
SESSION_ENVELOPE_VERSION = 1
MAX_SESSION_FORMAT_VERSION = 16
DETACHED_FINDING_FORMAT_VERSION = 11
#: Resolve/Waive decisions and agent proposals on footing findings.
DISPOSITION_FORMAT_VERSION = 14
#: Human preparer and reviewer sign-offs on workpaper sections.
SECTION_SIGNOFF_FORMAT_VERSION = 15
#: Pages cropped inside the binder.
PAGE_CROP_FORMAT_VERSION = 16
_ATTRIBUTION_KEYS = {"actor", "run"}
_SIGNOFF_KEYS = {"id", "role", "initials", "date", "at", "actor", "title", "pages", "supersedes"}
_SIGNOFF_REQUIRED = _SIGNOFF_KEYS - {"supersedes"}
_SIGNOFF_ID = re.compile(r"so_[0-9]{1,16}")
_SIGNOFF_INITIALS = re.compile(r"[A-Za-z](?:[A-Za-z0-9.' -]{0,10}[A-Za-z0-9.])?")
_SIGNOFF_PAGE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_SHA256_HEX = re.compile(r"[a-f0-9]{64}")
_CALENDAR_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_MAX_SAFE_INTEGER = 9_007_199_254_740_991
#: Envelope flag: `evidence_text_v1` also covers every live page a section
#: sign-off names. Envelopes written before this flag hash tape-linked pages
#: only, so a signed page they never measured is not reported as changed text.
EVIDENCE_SIGNED_KEY = "evidence_signed_v1"
#: Envelope map of live signed page IDs to SHA-256 digests of bounded,
#: content-only page renders (excluding annotations and interactive form
#: widgets). Absent on envelopes written before visual signed-page evidence
#: shipped; present on every signed binder written by this engine so missing,
#: malformed, or unprovable visual entries fail conservatively on reopen.
EVIDENCE_SIGNED_VISUAL_KEY = "evidence_signed_visual_v1"
_VISUAL_EVIDENCE_DOMAIN = "evidence-signed-visual-v1"
_VISUAL_EVIDENCE_MAX_EDGE = 1024
_VISUAL_EVIDENCE_MAX_PIXELS = _VISUAL_EVIDENCE_MAX_EDGE * _VISUAL_EVIDENCE_MAX_EDGE
_VISUAL_EVIDENCE_MAX_PAGE_POINTS = 20_000.0
_VISUAL_EVIDENCE_SCALE_STEPS = 8
#: Envelope map of live signed page IDs to SHA-256 digests of canonicalized
#: interactive form widgets (values, inherited field values, checkbox/button
#: states, geometry, and appearance streams/resources), keeping ordinary
#: editable workpaper annotations separate. Absent on envelopes written before
#: widget evidence shipped; present on every signed binder written by this
#: engine so missing, malformed, or unprovable widget evidence fails
#: conservatively on reopen.
EVIDENCE_SIGNED_WIDGET_KEY = "evidence_signed_widget_v1"
_WIDGET_EVIDENCE_DOMAIN = "evidence-signed-widget-v1"
_WIDGET_EVIDENCE_MAX_PAGE_ANNOTS = 5_000
_WIDGET_EVIDENCE_MAX_PAGE_WIDGETS = 1_000
_WIDGET_EVIDENCE_MAX_ACROFORM_NODES = 10_000
_WIDGET_EVIDENCE_MAX_ANCESTOR_DEPTH = 32
_WIDGET_EVIDENCE_MAX_OBJECT_DEPTH = 32
_WIDGET_EVIDENCE_MAX_PAGE_OBJECTS = 20_000
_WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS = 5_000
_WIDGET_EVIDENCE_MAX_STRING_BYTES = 1 * 1024 * 1024
_WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES = 16 * 1024 * 1024
_WIDGET_EVIDENCE_MAX_STREAM_BYTES = 4 * 1024 * 1024
_WIDGET_EVIDENCE_MAX_PAGE_STREAM_BYTES = 16 * 1024 * 1024
_WIDGET_STREAM_TRANSPORT_KEYS = frozenset({"/Length", "/Filter", "/DecodeParms", "/DL"})
_WIDGET_DEFAULT_FLATE_DECODE_PARMS = {
    "/Predictor": 1,
    "/Colors": 1,
    "/BitsPerComponent": 8,
    "/Columns": 1,
}
_WIDGET_INHERITED_KEYS = (
    Name("/FT"), Name("/Ff"), Name("/V"), Name("/DV"), Name("/RV"),
    Name("/Opt"), Name("/I"), Name("/TI"), Name("/MaxLen"), Name("/DS"),
)
_WIDGET_ACROFORM_INHERITED_KEYS = (Name("/DA"), Name("/Q"))
_WIDGET_NODE_FIELD_KEYS = (
    Name("/T"), Name("/TU"), Name("/TM"), Name("/FT"), Name("/Ff"),
    Name("/V"), Name("/DV"), Name("/RV"), Name("/Opt"), Name("/I"),
    Name("/TI"), Name("/DA"), Name("/Q"), Name("/MaxLen"), Name("/DS"),
    Name("/Lock"), Name("/SV"),
)
_WIDGET_ANNOT_KEYS = (
    Name("/Subtype"), Name("/Rect"), Name("/F"), Name("/AS"), Name("/AP"),
    Name("/MK"), Name("/BS"), Name("/Border"), Name("/C"), Name("/H"),
    Name("/Contents"), Name("/NM"), Name("/OC"), Name("/Rotate"),
)
_WIDGET_FORM_HINT_KEYS = (
    Name("/FT"), Name("/V"), Name("/AS"), Name("/T"), Name("/DV"), Name("/RV"),
)

#: Annotations generated from the editable session carry `/WPT_Data`.
WPT_DATA = Name("/WPT_Data")
#: Imported review data is provenance, not part of this binder's editable
#: session. Separate keys also keep older engines from deleting these marks.
WPT_SOURCE_DATA = Name("/WPT_SourceData")
WPT_SOURCE_NAME = Name("/WPT_SourceName")

#: Non-sensitive document marker on a copy whose LedgerPDF annotations were
#: painted into page content. It carries no session, client name, source path,
#: or other provenance; its only job is to stop the desktop app from presenting
#: permanent ink as though it were still clickable review work.
WPT_FLATTENED = Name("/WPT_Flattened")

#: The session's id for this page, written on the page itself at save. Another
#: program that reorders pages carries it along, so a swap of two same-size
#: pages, which their geometry cannot show, is still recognized on reopen.
WPT_PAGE = Name("/WPT_Page")
#: Envelope key for the random value that makes one save's page names its own.
PAGE_TOKEN_KEY = "page_token"


# ---------------------------------------------------------------- fingerprint


def stamp_page_ids(pdf: pikepdf.Pdf, ids: list[str] | None, token: str = "") -> None:
    """Name each page for the session being saved, or clear names carried in from sources."""
    for index, page in enumerate(pdf.pages):
        if ids is not None and index < len(ids) and isinstance(ids[index], str):
            page.obj[WPT_PAGE] = String(f"{token}:{ids[index]}")
        elif WPT_PAGE in page.obj:
            del page.obj[WPT_PAGE]


def _named_pages(pdf: pikepdf.Pdf, envelope: dict) -> list[str | None] | None:
    """The page id this save wrote on each page of the file, or None where there is none.

    Every save has its own token, because short page ids repeat from binder to
    binder. None for the whole file means an older binder that never named its pages.
    """
    token = envelope.get(PAGE_TOKEN_KEY)
    if not isinstance(token, str) or not token:
        return None
    prefix = f"{token}:"
    names = [str(page.obj[WPT_PAGE]) if WPT_PAGE in page.obj else "" for page in pdf.pages]
    return [name.removeprefix(prefix) if name.startswith(prefix) else None for name in names]


def _page_order_from_stamps(pdf: pikepdf.Pdf, envelope: dict) -> list[int] | None:
    """Where each page of the file sat when it was saved.

    An empty list means the order cannot be told: a page was replaced, repeated
    or lost its name. None means an older binder that never named its pages.
    """
    names = _named_pages(pdf, envelope)
    if names is None:
        return None
    ids = [page.get("id") if isinstance(page, dict) else None for page in envelope["session"].get("pages", [])]
    positions = {pid: index for index, pid in enumerate(ids)}
    if len(positions) != len(ids) or len(set(names)) != len(names) or set(names) != set(ids):
        return []
    return [positions[name] for name in names]


def _page_ids_in_file(pdf: pikepdf.Pdf, envelope: dict) -> list[str | None] | None:
    """The saved page each page of the file still is, or None for one that cannot be told.

    None for the whole file when another program dropped every name. No sheet can
    then be told from another, so the caller warns instead of taking all marks off.
    """
    if not any(WPT_PAGE in page.obj for page in pdf.pages):
        return None
    names = _named_pages(pdf, envelope) or []
    ids = [page.get("id") if isinstance(page, dict) else None for page in envelope["session"].get("pages", [])]
    return [name if names.count(name) == 1 and ids.count(name) == 1 else None for name in names]


def page_geometry_fingerprint(pdf: pikepdf.Pdf, saved_order: list[int] | None = None) -> str:
    """Structural fingerprint of the page grid that marks are anchored to.

    Covers exactly what mark placement depends on: page count, page order, and
    each page's box geometry and rotation. Deliberately excludes content-stream
    bytes — a lossless rewrite recompresses those, and a check that fires on a
    save which changed nothing a preparer would see is a check people learn to
    ignore.

    Floats are rounded to 3 decimals so `612` and `612.00000` agree.

    ``saved_order`` gives each page's place at the last save, to measure a file
    another program has since reordered in the order it was saved in.
    """
    digest = hashlib.sha256()
    pages = list(pdf.pages)
    if saved_order:
        pages = [page for _, page in sorted(zip(saved_order, pages, strict=True), key=lambda pair: pair[0])]
    for index, page in enumerate(pages):
        def box(name: str) -> list[float]:
            try:
                return [round(float(v), 3) for v in page[name]]
            except (KeyError, AttributeError):
                return []

        media = box("/MediaBox")
        crop = box("/CropBox") or media
        try:
            rotate = int(page.get("/Rotate", 0)) % 360
        except (AttributeError, TypeError, ValueError):
            rotate = 0
        digest.update(
            json.dumps(
                {"i": index, "media": media, "crop": crop, "rotate": rotate},
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
    return digest.hexdigest()


def _stated_cents(text: str) -> int | None:
    if not isinstance(text, str):
        return None
    token = text
    negative = False
    if token.startswith("(") and token.endswith(")"):
        negative, token = True, token[1:-1]
    elif token.startswith(("-", "\u2212")):
        negative, token = True, token[1:]
    elif token.endswith("-"):
        negative, token = True, token[:-1]
    elif len(token) > 1 and token[0] in "£€$" and token[1] in "-\u2212":
        negative, token = True, token[0] + token[2:]
    matched = re.fullmatch(
        r"[£€$]?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]{1,2}))?",
        token,
    )
    if matched is None:
        return None
    whole = matched.group(1).replace(",", "").lstrip("0") or "0"
    if len(whole) > 14:
        return None
    cents = int(whole) * 100 + int((matched.group(2) or "").ljust(2, "0") or "0")
    if cents > 9_007_199_254_740_991 or (negative and cents == 0):
        return None
    replayed = float(cents) / 100.0 * 100.0
    fraction, integral = math.modf(replayed)
    if int(integral) + (1 if fraction >= 0.5 else 0) != cents:
        return None
    return -cents if negative else cents


def _validate_page_crops(pages: list, version: int) -> None:
    """A crop decides where every mark on the page belongs, so a damaged one is refused."""
    for page in pages:
        origin = page.get("evidenceOrigin")
        kept = origin.get("kept") if isinstance(origin, dict) else None
        crop = page.get("crop")
        if crop is None and kept is None:
            continue
        if version < PAGE_CROP_FORMAT_VERSION:
            raise ValueError("A saved page crop requires binder format 16.")
        if any(value is not None and not is_page_crop(value) for value in (crop, kept)):
            raise ValueError("Invalid saved page crop.")


def _evidence_rect(source: dict, pages: dict[str, dict]):
    """A printed figure's place on its whole original page. Mirrors `evidenceRect` in the app."""
    rect = source.get("rect")
    page = pages.get(source.get("page")) or {}
    origin = page.get("evidenceOrigin")
    kept = origin.get("kept") if isinstance(origin, dict) else None
    crop = page.get("crop")
    if (kept is None and crop is None) or not isinstance(rect, list) or len(rect) != 4 or any(
            type(value) not in (int, float) or not math.isfinite(value) for value in rect):
        return rect
    turn = page.get("rotate") or 0
    for frame in (crop, kept):
        if frame is not None:
            rect = rect_within(rect, turn_rect(frame, turn))
    return rect


def _same_source_occurrence(first: dict, second: dict) -> bool:
    if (first.get("sourceIndex") != second.get("sourceIndex") or
            first.get("fingerprint") != second.get("fingerprint")):
        return False
    a, b = first.get("rect"), second["rect"]
    if (not isinstance(a, list) or len(a) != 4 or
            any(type(value) not in (int, float) or not math.isfinite(value) for value in a)):
        return False
    def matches(box):
        return all(type(value) in (int, float) and math.isfinite(value) and
                   abs(value - edge) < 0.00001 for value, edge in zip(box, b))
    if matches(a):
        return True
    if first.get("page") == second.get("page") or first.get("text") != second.get("text"):
        return False
    x0, y0, x1, y1 = a
    return any(matches(box) for box in ((1-y1, x0, 1-y0, x1),
                                        (1-x1, 1-y1, 1-x0, 1-y0),
                                        (y0, 1-x1, y1, 1-x0)))


_ISO_UTC = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    r"(?::[0-5][0-9](?:\.[0-9]+)?)?Z"
)


def _iso_utc(value: object) -> bool:
    """The renderer's `z.iso.datetime()`: a real calendar date, UTC `Z`, no offset."""
    if not isinstance(value, str):
        return False
    matched = _ISO_UTC.fullmatch(value)
    if matched is None:
        return False
    year, month, day = (int(part) for part in matched.groups())
    if not 1 <= month <= 12:
        return False
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
    return 1 <= day <= days


def _valid_disposition(record: object, actor: str) -> bool:
    """One Resolve/Waive decision (human) or proposal (agent), strictly shaped."""
    if not isinstance(record, dict):
        return False
    if set(record) - {"decision", "reason", "by", "at"} - _ATTRIBUTION_KEYS:
        return False
    if record.get("decision") not in ("resolved", "waived"):
        return False
    for key in ("reason", "by"):
        if not isinstance(record.get(key), str) or not record[key].strip():
            return False
    if not _iso_utc(record.get("at")):
        return False
    if record.get("actor") != actor:
        return False
    run = record.get("run")
    return (isinstance(run, str) and bool(run)) if actor == "agent" else run is None


def _validate_dispositions(item: dict, version: int) -> None:
    """A decision needs a v14 label and a human author; a proposal an agent run."""
    disposition = item.get("disposition")
    proposals = item.get("proposals")
    if disposition is None and proposals is None:
        return
    if version < DISPOSITION_FORMAT_VERSION:
        raise ValueError("A footing disposition requires editable session format 14.")
    if disposition is not None and not _valid_disposition(disposition, "human"):
        raise ValueError("Invalid saved footing disposition.")
    # An empty proposal list is not a record; the renderer treats it as damaged too.
    if proposals is not None and (
            not isinstance(proposals, list) or not proposals or
            any(not _valid_disposition(proposal, "agent") for proposal in proposals)):
        raise ValueError("Invalid saved footing disposition proposal.")


def _calendar_date(value: object) -> bool:
    """The renderer's sign-off date: a real YYYY-MM-DD calendar day."""
    if not isinstance(value, str):
        return False
    matched = _CALENDAR_DATE.fullmatch(value)
    if matched is None:
        return False
    year, month, day = (int(part) for part in matched.groups())
    if year < 1 or not 1 <= month <= 12:
        return False
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
    return 1 <= day <= days


def _valid_signoff(record: object) -> bool:
    """One human sign-off, shaped exactly as section-signoff-record.ts writes it."""
    if not isinstance(record, dict) or set(record) - _SIGNOFF_KEYS or _SIGNOFF_REQUIRED - set(record):
        return False
    if not isinstance(record["id"], str) or _SIGNOFF_ID.fullmatch(record["id"]) is None:
        return False
    if record["role"] not in ("preparer", "reviewer"):
        return False
    # Only a person signs. There is no agent form and no run on this record.
    if record["actor"] != "human":
        return False
    if not isinstance(record["initials"], str) or _SIGNOFF_INITIALS.fullmatch(record["initials"]) is None:
        return False
    if not _calendar_date(record["date"]) or not _iso_utc(record["at"]):
        return False
    title = record["title"]
    if not isinstance(title, str) or not 1 <= len(title) <= 240:
        return False
    pages = record["pages"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= 10_000:
        return False
    seen = set()
    for page in pages:
        if (not isinstance(page, dict) or set(page) != {"id", "fingerprint", "sourceIndex"} or
                not isinstance(page["id"], str) or _SIGNOFF_PAGE_ID.fullmatch(page["id"]) is None or
                page["id"] in seen or
                not isinstance(page["fingerprint"], str) or _SHA256_HEX.fullmatch(page["fingerprint"]) is None or
                type(page["sourceIndex"]) is not int or not 0 <= page["sourceIndex"] <= _MAX_SAFE_INTEGER):
            return False
        seen.add(page["id"])
    if "supersedes" in record:
        replaced = record["supersedes"]
        if (not isinstance(replaced, list) or not 1 <= len(replaced) <= 1000 or
                len(set(map(str, replaced))) != len(replaced) or
                any(not isinstance(item, str) or _SIGNOFF_ID.fullmatch(item) is None for item in replaced)):
            return False
    return True


def _validate_signoffs(session: dict, version: int) -> None:
    """Section sign-offs are human, need format 15, and are never repaired or dropped."""
    signoffs = session.get("sectionSignoffs")
    if signoffs is None:
        return
    if not isinstance(signoffs, list) or len(signoffs) > 10_000:
        raise ValueError("Invalid saved section sign-offs.")
    if not signoffs:
        return
    if version < SECTION_SIGNOFF_FORMAT_VERSION:
        raise ValueError("A section sign-off requires editable session format 15.")
    roles: dict[str, str] = {}
    superseded: set[str] = set()
    for record in signoffs:
        if not _valid_signoff(record) or record["id"] in roles:
            raise ValueError("Invalid saved section sign-off.")
        # Only an earlier sign-off in the same role can be superseded, and only once.
        for earlier in record.get("supersedes", []):
            if roles.get(earlier) != record["role"] or earlier in superseded:
                raise ValueError("Invalid superseded section sign-off.")
            superseded.add(earlier)
        roles[record["id"]] = record["role"]


def _validate_saved_findings(session: dict) -> None:
    """Keep page-removed findings intact and refuse unreadable future models."""
    if not isinstance(session, dict):
        raise ValueError("Invalid editable session.")
    version = session.get("formatVersion")
    if type(version) is not int or not 1 <= version <= MAX_SESSION_FORMAT_VERSION:
        raise ValueError("Unsupported editable session format version.")
    _validate_signoffs(session, version)
    # The original single-file v1 payload named its stable page table binder_pages.
    pages = session.get("pages", session.get("binder_pages") if version == 1 else None)
    if not isinstance(pages, list) or any(not isinstance(page, dict) or
                                          not isinstance(page.get("id"), str) for page in pages):
        raise ValueError("Invalid editable session pages.")
    _validate_page_crops(pages, version)
    page_by_id = {page["id"]: page for page in pages}
    live = set(page_by_id)
    findings = session.get("footingExceptions", [])
    if not isinstance(findings, list):
        raise ValueError("Invalid saved footing findings.")
    if findings and not pages:
        raise ValueError("A binder with open footing findings needs a physical page to carry its session.")
    tapes = session.get("tapes", [])
    if not isinstance(tapes, list):
        raise ValueError("Invalid saved calculator tapes.")
    for tape in tapes:
        if not isinstance(tape, dict):
            raise ValueError("Invalid saved calculator tape.")
        footing = tape.get("footing")
        if footing is not None and not isinstance(footing, dict):
            raise ValueError("Invalid saved calculator footing.")
        source = footing.get("statedSource") if isinstance(footing, dict) else None
        if source is None:
            continue
        if (version < 13 or not isinstance(source, dict) or
                not isinstance(source.get("page"), str) or not source["page"] or
                not isinstance(source.get("fingerprint"), str) or
                len(source["fingerprint"]) != 64 or
                any(c not in "0123456789abcdef" for c in source["fingerprint"]) or
                type(source.get("sourceIndex")) is not int or source["sourceIndex"] < 0 or
                not isinstance(source.get("text"), str) or not source["text"] or
                not isinstance(source.get("rect"), list) or len(source["rect"]) != 4 or
                any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
                    for v in source["rect"]) or
                not (source["rect"][0] < source["rect"][2] and
                     source["rect"][1] < source["rect"][3])):
            raise ValueError("Invalid saved stated-total evidence.")
        expected = footing.get("expectedCents")
        if type(expected) is not int or _stated_cents(source["text"]) != expected:
            raise ValueError("Saved stated-total evidence does not match its signed cents.")
        entries = tape.get("entries")
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("Invalid saved stated-total tape lines.")
        if any(isinstance(entry.get("source"), dict) and
               _same_source_occurrence(
                   {**entry["source"], "rect": _evidence_rect(entry["source"], page_by_id)},
                   {**source, "rect": _evidence_rect(source, page_by_id)}) for entry in entries):
            raise ValueError("Saved stated-total evidence reuses an addend occurrence.")
    for item in findings:
        if not isinstance(item, dict) or not isinstance(item.get("page"), str) or not item["page"]:
            raise ValueError("Invalid saved footing finding page.")
        _validate_dispositions(item, version)
        removed = item.get("removedPage")
        if removed is None:
            if item["page"] not in live:
                raise ValueError("A footing finding lost its page without a removal snapshot.")
            continue
        if (version < DETACHED_FINDING_FORMAT_VERSION or item["page"] in live or
                not isinstance(removed, dict) or set(removed) != {"pageNumber", "label"} or
                type(removed["pageNumber"]) is not int or
                not 1 <= removed["pageNumber"] <= 9_007_199_254_740_991 or
                not isinstance(removed["label"], str) or len(removed["label"]) > 1024):
            raise ValueError("Invalid removed-page footing finding.")
        if not isinstance(item.get("followUps"), list):
            raise ValueError("Removed-page footing finding lost its follow-up history.")


def _envelope_bytes(session: dict, pdf: pikepdf.Pdf, page_token: str) -> bytes:
    """Wrap a session in the envelope that is actually embedded.

    `payload_sha256` covers the session alone, so a truncated or mangled payload
    is distinguishable from an intact one. `binder_fingerprint` is the page
    geometry the session was written against, compared on reopen.
    """
    _validate_saved_findings(session)
    session = normalized_graphic_state(session)
    body = json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")
    envelope = {
        "wpt_session_version": SESSION_ENVELOPE_VERSION,
        "written_by": f"ledgerpdf/{__version__}",
        "payload_sha256": hashlib.sha256(body).hexdigest(),
        "binder_fingerprint": {
            "algo": "page-geometry-v1",
            "sha256": page_geometry_fingerprint(pdf),
        },
        PAGE_TOKEN_KEY: page_token,
        "session": session,
    }
    targets = _evidence_page_ids(session)
    signed = _signed_page_ids(session)
    has_live_targets = any(
        isinstance(page, dict) and page.get("id") in targets
        for page in session.get("pages", [])
    )
    pdf_bytes = _pdf_snapshot_bytes(pdf) if has_live_targets else None
    evidence = _evidence_text_fingerprints(pdf, session, _pdf_bytes=pdf_bytes)
    if evidence:
        envelope["evidence_text_v1"] = evidence
    if signed:
        envelope[EVIDENCE_SIGNED_KEY] = True
        envelope[EVIDENCE_SIGNED_VISUAL_KEY] = _evidence_visual_fingerprints(
            pdf, session, _pdf_bytes=pdf_bytes
        )
        envelope[EVIDENCE_SIGNED_WIDGET_KEY] = _evidence_widget_fingerprints(
            pdf, session
        )
    edit_revisions = _evidence_edit_revisions(pdf)
    if edit_revisions:
        envelope["evidence_edit_v2"] = edit_revisions
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _is_sha256_hex(value: object) -> bool:
    return isinstance(value, str) and _SHA256_HEX.fullmatch(value) is not None


def _pdf_snapshot_bytes(pdf: pikepdf.Pdf) -> bytes:
    stream = io.BytesIO()
    pdf.save(stream)
    return stream.getvalue()


def _visual_scale(width_pt: float, height_pt: float) -> float | None:
    """Bounded scale (at most 1.0x / 72 dpi) whose bitmap fits within _VISUAL_EVIDENCE_MAX_EDGE."""
    if (not math.isfinite(width_pt) or not math.isfinite(height_pt) or
            width_pt <= 0 or height_pt <= 0 or
            max(width_pt, height_pt) > _VISUAL_EVIDENCE_MAX_PAGE_POINTS):
        return None
    scale = min(1.0, _VISUAL_EVIDENCE_MAX_EDGE / max(width_pt, height_pt))
    for _ in range(_VISUAL_EVIDENCE_SCALE_STEPS):
        if max(math.ceil(width_pt * scale), math.ceil(height_pt * scale)) <= _VISUAL_EVIDENCE_MAX_EDGE:
            return scale
        scale = math.nextafter(scale, 0.0)
    return None


def _render_visual_digest(page) -> str | None:
    """Hash one page's bounded content-only render (no annotations or form widgets)."""
    width_pt, height_pt = page.get_size()
    scale = _visual_scale(float(width_pt), float(height_pt))
    if scale is None:
        return None
    bitmap = page.render(
        scale=scale,
        draw_annots=False,
        may_draw_forms=False,
        fill_color=(255, 255, 255, 255),
        optimize_mode=None,
        no_smoothtext=False,
        no_smoothimage=False,
        no_smoothpath=False,
    )
    try:
        pil_image = bitmap.to_pil()
        try:
            rgb = pil_image if pil_image.mode == "RGB" else pil_image.convert("RGB")
            try:
                width, height = rgb.size
                if (width < 1 or height < 1 or
                        max(width, height) > _VISUAL_EVIDENCE_MAX_EDGE or
                        width * height > _VISUAL_EVIDENCE_MAX_PIXELS):
                    return None
                digest = hashlib.sha256(
                    f"{_VISUAL_EVIDENCE_DOMAIN}:{width}x{height}:".encode("ascii")
                )
                digest.update(rgb.tobytes())
                return digest.hexdigest()
            finally:
                if rgb is not pil_image:
                    rgb.close()
        finally:
            pil_image.close()
    finally:
        bitmap.close()


def _evidence_visual_fingerprints(
    pdf: pikepdf.Pdf,
    session: dict,
    *,
    _pdf_bytes: bytes | None = None,
) -> dict[str, str]:
    """Bind live signed pages to bounded content-only visual renders.

    Native text hashes do not see raster pixel or vector-only changes on signed
    scans. Render only live signed pages, without annotations or interactive
    form widgets, so editable review marks do not disturb source-page identity.
    Any page whose visual proof cannot be computed is omitted so reopen fails
    conservatively for that page.
    """
    targets = _signed_page_ids(session)
    if not targets:
        return {}
    pages = session.get("pages", [])
    if not isinstance(pages, list):
        return {}
    counts: dict[str, int] = {}
    for entry in pages:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            pid = entry["id"]
            if pid in targets:
                counts[pid] = counts.get(pid, 0) + 1
    wanted = [
        (i, entry["id"])
        for i, entry in enumerate(pages)
        if isinstance(entry, dict) and counts.get(entry.get("id")) == 1
    ]
    if not wanted:
        return {}
    try:
        import pypdfium2 as pdfium
        data = _pdf_snapshot_bytes(pdf) if _pdf_bytes is None else _pdf_bytes
        expected_pages = len(pdf.pages)
    except Exception:
        return {}

    result: dict[str, str] = {}
    try:
        with pdfium.PdfDocument(data) as document:
            if len(document) != expected_pages:
                return {}
            for i, pid in wanted:
                if not 0 <= i < len(document):
                    continue
                page = None
                try:
                    page = document[i]
                    digest = _render_visual_digest(page)
                    if digest is not None:
                        result[pid] = digest
                except Exception:
                    continue
                finally:
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
    except Exception:
        return {}
    return result


class _WidgetEvidenceUnprovable(Exception):
    """Raised when signed-page form widget evidence cannot be boundedly proven."""


def _pdf_objgen(obj: object) -> tuple[int, int]:
    try:
        og = tuple(obj.objgen)
        if len(og) == 2 and type(og[0]) is int and type(og[1]) is int:
            return og
    except (AttributeError, TypeError):
        pass
    return (0, 0)


def _sync_acroform_appearances_if_needed(pdf: pikepdf.Pdf) -> None:
    """Match export_binder's /NeedAppearances generation before hashing widgets."""
    try:
        acro = pdf.Root.get(Name("/AcroForm"))
        if (isinstance(acro, pikepdf.Dictionary)
                and acro.get(Name("/NeedAppearances")) is True
                and pdf.acroform.exists):
            pdf.acroform.generate_appearances_if_needed()
    except Exception:
        pass


def _is_default_flate_decode_parms(parms: pikepdf.Dictionary) -> bool:
    if len(parms) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
        return False
    for key, value in parms.items():
        if value is None:
            continue
        expected = _WIDGET_DEFAULT_FLATE_DECODE_PARMS.get(str(key))
        if expected is None or type(value) is not int or value != expected:
            return False
    return True


def _classify_widget_stream_filter(flt: object, decode_parms: object) -> str:
    """Return 'raw' or 'flate' for boundedly decodable streams; fail closed otherwise."""
    is_unfiltered = flt is None or (isinstance(flt, Array) and len(flt) == 0)
    if is_unfiltered:
        if decode_parms is None:
            return "raw"
        if isinstance(decode_parms, pikepdf.Dictionary) and len(decode_parms) == 0:
            return "raw"
        if isinstance(decode_parms, Array) and len(decode_parms) == 0:
            return "raw"
        raise _WidgetEvidenceUnprovable("unexpected /DecodeParms on unfiltered stream")

    if flt == Name("/FlateDecode"):
        if decode_parms is None:
            return "flate"
        if (isinstance(decode_parms, pikepdf.Dictionary)
                and _is_default_flate_decode_parms(decode_parms)):
            return "flate"
        raise _WidgetEvidenceUnprovable("unsupported FlateDecode /DecodeParms")

    if isinstance(flt, Array) and len(flt) == 1 and flt[0] == Name("/FlateDecode"):
        if decode_parms is None:
            return "flate"
        if (isinstance(decode_parms, pikepdf.Dictionary)
                and _is_default_flate_decode_parms(decode_parms)):
            return "flate"
        if isinstance(decode_parms, Array) and len(decode_parms) == 1:
            entry = decode_parms[0]
            if entry is None:
                return "flate"
            if isinstance(entry, pikepdf.Dictionary) and _is_default_flate_decode_parms(entry):
                return "flate"
        raise _WidgetEvidenceUnprovable("unsupported FlateDecode /DecodeParms")

    raise _WidgetEvidenceUnprovable("unsupported stream filter")


def _precheck_widget_stream_lengths(
    stream: pikepdf.Stream,
    *,
    raw_limit: int,
    decoded_limit: int,
) -> None:
    declared_length = stream.get(Name("/Length"))
    if declared_length is not None:
        if (isinstance(declared_length, bool)
                or not isinstance(declared_length, int)
                or declared_length < 0):
            raise _WidgetEvidenceUnprovable("malformed stream /Length")
        if declared_length > raw_limit:
            raise _WidgetEvidenceUnprovable("stream /Length exceeds byte limit")

    declared_dl = stream.get(Name("/DL"))
    if declared_dl is not None:
        if (isinstance(declared_dl, bool)
                or not isinstance(declared_dl, int)
                or declared_dl < 0):
            raise _WidgetEvidenceUnprovable("malformed stream /DL")
        if declared_dl > decoded_limit:
            raise _WidgetEvidenceUnprovable("stream /DL exceeds byte limit")


def _read_widget_stream_bytes(stream: pikepdf.Stream, budget: dict[str, int]) -> bytes:
    if stream.get(Name("/F")) is not None:
        raise _WidgetEvidenceUnprovable("external stream reference")
    remaining = _WIDGET_EVIDENCE_MAX_PAGE_STREAM_BYTES - budget["stream_bytes"]
    if remaining < 0:
        raise _WidgetEvidenceUnprovable("page stream budget exceeded")
    limit = min(_WIDGET_EVIDENCE_MAX_STREAM_BYTES, remaining)

    mode = _classify_widget_stream_filter(
        stream.get(Name("/Filter")),
        stream.get(Name("/DecodeParms")),
    )
    raw_limit = (
        min(_WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES, limit)
        if mode == "raw"
        else _WIDGET_EVIDENCE_MAX_RAW_STREAM_BYTES
    )
    _precheck_widget_stream_lengths(stream, raw_limit=raw_limit, decoded_limit=limit)

    try:
        raw = bytes(stream.read_raw_bytes())
    except Exception as exc:
        raise _WidgetEvidenceUnprovable("unreadable stream") from exc
    if len(raw) > raw_limit:
        raise _WidgetEvidenceUnprovable("raw stream exceeds byte limit")

    if mode == "raw":
        data = raw
    else:
        if not raw:
            data = b""
        else:
            decompressor = zlib.decompressobj()
            try:
                data = decompressor.decompress(raw, limit + 1)
            except zlib.error as exc:
                raise _WidgetEvidenceUnprovable("corrupt FlateDecode stream") from exc
            if not decompressor.eof or decompressor.unconsumed_tail or len(data) > limit:
                raise _WidgetEvidenceUnprovable("FlateDecode stream exceeds byte limit")

    if len(data) > limit:
        raise _WidgetEvidenceUnprovable("stream exceeds byte limit")
    budget["stream_bytes"] += len(data)
    if budget["stream_bytes"] > _WIDGET_EVIDENCE_MAX_PAGE_STREAM_BYTES:
        raise _WidgetEvidenceUnprovable("page stream budget exceeded")
    return data


def _canonical_pdf_digest(
    obj: object,
    *,
    depth: int,
    active: set[tuple[int, int]],
    memo: dict[tuple[int, int], tuple[str, int]],
    budget: dict[str, int],
) -> tuple[str, int]:
    """Bounded, objgen-independent Merkle SHA-256 digest of a PDF object graph."""
    if depth > _WIDGET_EVIDENCE_MAX_OBJECT_DEPTH:
        raise _WidgetEvidenceUnprovable("object nesting depth exceeded")
    budget["objects"] += 1
    if budget["objects"] > _WIDGET_EVIDENCE_MAX_PAGE_OBJECTS:
        raise _WidgetEvidenceUnprovable("page object budget exceeded")

    if obj is None:
        return hashlib.sha256(b"null").hexdigest(), 0
    if isinstance(obj, bool):
        return hashlib.sha256(b"bool:1" if obj else b"bool:0").hexdigest(), 0
    if isinstance(obj, int):
        if abs(obj) > 1_000_000_000:
            token = f"int:{obj}".encode("ascii")
        else:
            token = f"num:{float(obj):.6f}".encode("ascii")
        return hashlib.sha256(token).hexdigest(), 0
    if isinstance(obj, (Decimal, float)):
        try:
            val = float(obj)
        except (OverflowError, ValueError) as exc:
            raise _WidgetEvidenceUnprovable("non-finite numeric value") from exc
        if not math.isfinite(val):
            raise _WidgetEvidenceUnprovable("non-finite numeric value")
        if abs(val) > 1_000_000_000 and val.is_integer():
            token = f"int:{int(obj)}".encode("ascii")
        else:
            rounded = round(val, 6)
            if rounded == 0.0:
                rounded = 0.0
            token = f"num:{rounded:.6f}".encode("ascii")
        return hashlib.sha256(token).hexdigest(), 0
    if isinstance(obj, Name):
        raw_name = str(obj).encode("utf-8", "surrogateescape")
        if len(raw_name) > _WIDGET_EVIDENCE_MAX_STRING_BYTES:
            raise _WidgetEvidenceUnprovable("name exceeds byte limit")
        return hashlib.sha256(b"name:" + raw_name).hexdigest(), 0
    if isinstance(obj, String):
        raw_str = bytes(obj)
        if len(raw_str) > _WIDGET_EVIDENCE_MAX_STRING_BYTES:
            raise _WidgetEvidenceUnprovable("string exceeds byte limit")
        return hashlib.sha256(b"str:" + raw_str).hexdigest(), 0

    og = _pdf_objgen(obj)
    if og[0] > 0:
        if og in active:
            raise _WidgetEvidenceUnprovable("cyclic PDF object reference")
        cached = memo.get(og)
        if cached is not None:
            cached_digest, cached_height = cached
            if depth + cached_height > _WIDGET_EVIDENCE_MAX_OBJECT_DEPTH:
                raise _WidgetEvidenceUnprovable("cached object depth exceeded")
            return cached_digest, cached_height
        active.add(og)

    try:
        if isinstance(obj, pikepdf.Stream):
            data = _read_widget_stream_bytes(obj, budget)
            items: list[tuple[bytes, object]] = []
            for k, v in obj.stream_dict.items():
                key_str = str(k)
                if key_str in _WIDGET_STREAM_TRANSPORT_KEYS or v is None:
                    continue
                items.append((key_str.encode("utf-8", "surrogateescape"), v))
                if len(items) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
                    raise _WidgetEvidenceUnprovable("stream dict exceeds item limit")
            items.sort(key=lambda pair: pair[0])
            h = hashlib.sha256(b"stream:")
            h.update(f"{len(items)}:".encode("ascii"))
            max_child_h = 0
            for key_bytes, val in items:
                val_digest, child_h = _canonical_pdf_digest(
                    val, depth=depth + 1, active=active, memo=memo, budget=budget
                )
                if child_h > max_child_h:
                    max_child_h = child_h
                h.update(f"{len(key_bytes)}:".encode("ascii"))
                h.update(key_bytes)
                h.update(b"=")
                h.update(val_digest.encode("ascii"))
                h.update(b";")
            h.update(f"data:{len(data)}:".encode("ascii"))
            h.update(hashlib.sha256(data).hexdigest().encode("ascii"))
            result = (h.hexdigest(), 1 + max_child_h)
        elif isinstance(obj, pikepdf.Dictionary):
            obj_type = obj.get(Name("/Type"))
            if obj_type in (Name("/Page"), Name("/Pages"), Name("/Catalog")):
                raise _WidgetEvidenceUnprovable("unexpected document-tree reference")
            items = []
            for k, v in obj.items():
                if v is None:
                    continue
                items.append((str(k).encode("utf-8", "surrogateescape"), v))
                if len(items) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
                    raise _WidgetEvidenceUnprovable("dictionary exceeds item limit")
            items.sort(key=lambda pair: pair[0])
            h = hashlib.sha256(b"dict:")
            h.update(f"{len(items)}:".encode("ascii"))
            max_child_h = 0
            for key_bytes, val in items:
                val_digest, child_h = _canonical_pdf_digest(
                    val, depth=depth + 1, active=active, memo=memo, budget=budget
                )
                if child_h > max_child_h:
                    max_child_h = child_h
                h.update(f"{len(key_bytes)}:".encode("ascii"))
                h.update(key_bytes)
                h.update(b"=")
                h.update(val_digest.encode("ascii"))
                h.update(b";")
            result = (h.hexdigest(), 1 + max_child_h)
        elif isinstance(obj, Array):
            if len(obj) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
                raise _WidgetEvidenceUnprovable("array exceeds item limit")
            h = hashlib.sha256(b"arr:")
            h.update(f"{len(obj)}:".encode("ascii"))
            max_child_h = 0
            for item in obj:
                item_digest, child_h = _canonical_pdf_digest(
                    item, depth=depth + 1, active=active, memo=memo, budget=budget
                )
                if child_h > max_child_h:
                    max_child_h = child_h
                h.update(item_digest.encode("ascii"))
                h.update(b";")
            result = (h.hexdigest(), 1 + max_child_h)
        else:
            raise _WidgetEvidenceUnprovable(f"unsupported PDF object type: {type(obj).__name__}")
    finally:
        if og[0] > 0:
            active.discard(og)

    if og[0] > 0:
        memo[og] = result
    return result


def _validate_widget_ap(ap: object) -> None:
    if ap is None:
        return
    if not isinstance(ap, pikepdf.Dictionary):
        raise _WidgetEvidenceUnprovable("malformed widget /AP")
    for mode in (Name("/N"), Name("/R"), Name("/D")):
        entry = ap.get(mode)
        if entry is None:
            continue
        if isinstance(entry, pikepdf.Stream):
            continue
        if isinstance(entry, pikepdf.Dictionary):
            if len(entry) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
                raise _WidgetEvidenceUnprovable("widget /AP state map exceeds limit")
            for state_val in entry.values():
                if state_val is not None and not isinstance(state_val, pikepdf.Stream):
                    raise _WidgetEvidenceUnprovable("malformed widget /AP state stream")
            continue
        raise _WidgetEvidenceUnprovable("malformed widget /AP entry")


def _widget_needs_acro_dr(widget: pikepdf.Dictionary) -> bool:
    ap = widget.get(Name("/AP"))
    if not isinstance(ap, pikepdf.Dictionary):
        return True
    normal = ap.get(Name("/N"))
    if isinstance(normal, pikepdf.Stream):
        return normal.get(Name("/Resources")) is None
    if isinstance(normal, pikepdf.Dictionary):
        if not normal:
            return True
        return any(
            isinstance(sub, pikepdf.Stream) and sub.get(Name("/Resources")) is None
            for sub in normal.values()
        )
    return True


def _is_widget_annot(annot: pikepdf.Dictionary) -> bool:
    subtype = annot.get(Name("/Subtype"))
    if subtype == Name("/Widget"):
        return True
    return subtype is None and any(annot.get(k) is not None for k in _WIDGET_FORM_HINT_KEYS)


def _collect_acroform_index(
    pdf: pikepdf.Pdf,
    signed_page_objgens: set[tuple[int, int]],
) -> tuple[
    pikepdf.Dictionary | None,
    dict[tuple[int, int], pikepdf.Dictionary],
    dict[tuple[int, int], list[pikepdf.Dictionary]],
    set[tuple[int, int]],
]:
    acro = pdf.Root.get(Name("/AcroForm"))
    if acro is None:
        return None, {}, {}, set()
    if not isinstance(acro, pikepdf.Dictionary):
        raise _WidgetEvidenceUnprovable("malformed /AcroForm")
    if acro.get(Name("/XFA")) is not None:
        raise _WidgetEvidenceUnprovable("XFA forms are not statically provable")

    reverse_parent_map: dict[tuple[int, int], pikepdf.Dictionary] = {}
    orphan_candidates: dict[tuple[int, int], list[pikepdf.Dictionary]] = {}
    reachable_field_nodes: set[tuple[int, int]] = set()

    fields = acro.get(Name("/Fields"))
    if fields is None:
        return acro, reverse_parent_map, orphan_candidates, reachable_field_nodes
    if not isinstance(fields, Array):
        raise _WidgetEvidenceUnprovable("malformed /AcroForm /Fields")
    if len(fields) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
        raise _WidgetEvidenceUnprovable("/AcroForm /Fields exceeds limit")

    visited_nodes = 0
    active_nodes: set[tuple[int, int]] = set()

    def walk(node: object, depth: int) -> None:
        nonlocal visited_nodes
        if depth > _WIDGET_EVIDENCE_MAX_ANCESTOR_DEPTH:
            raise _WidgetEvidenceUnprovable("AcroForm field tree too deep")
        if not isinstance(node, pikepdf.Dictionary):
            raise _WidgetEvidenceUnprovable("malformed AcroForm field node")
        visited_nodes += 1
        if visited_nodes > _WIDGET_EVIDENCE_MAX_ACROFORM_NODES:
            raise _WidgetEvidenceUnprovable("AcroForm field tree exceeds node limit")

        node_og = _pdf_objgen(node)
        if node_og[0] > 0:
            if node_og in active_nodes:
                raise _WidgetEvidenceUnprovable("cyclic AcroForm /Fields tree")
            if node_og in reachable_field_nodes:
                raise _WidgetEvidenceUnprovable("duplicate AcroForm field node reference")
            reachable_field_nodes.add(node_og)
            active_nodes.add(node_og)

        try:
            kids = node.get(Name("/Kids"))
            page_ref = node.get(Name("/P"))
            if isinstance(page_ref, pikepdf.Dictionary) and (
                node.get(Name("/Subtype")) == Name("/Widget") or kids is None
            ):
                page_og = _pdf_objgen(page_ref)
                if page_og in signed_page_objgens:
                    orphan_candidates.setdefault(page_og, []).append(node)

            if kids is not None:
                if not isinstance(kids, Array):
                    raise _WidgetEvidenceUnprovable("malformed /Kids array")
                if len(kids) > _WIDGET_EVIDENCE_MAX_CONTAINER_ITEMS:
                    raise _WidgetEvidenceUnprovable("/Kids array exceeds limit")
                for kid in kids:
                    if not isinstance(kid, pikepdf.Dictionary):
                        raise _WidgetEvidenceUnprovable("malformed /Kids entry")
                    kid_og = _pdf_objgen(kid)
                    if kid_og[0] > 0:
                        existing_parent = reverse_parent_map.get(kid_og)
                        if existing_parent is not None and _pdf_objgen(existing_parent) != node_og:
                            raise _WidgetEvidenceUnprovable("widget claimed by multiple parents")
                        reverse_parent_map[kid_og] = node
                    walk(kid, depth + 1)
        finally:
            if node_og[0] > 0:
                active_nodes.discard(node_og)

    for top in fields:
        walk(top, 0)

    return acro, reverse_parent_map, orphan_candidates, reachable_field_nodes


def _widget_ancestor_chain(
    widget: pikepdf.Dictionary,
    reverse_parent_map: dict[tuple[int, int], pikepdf.Dictionary],
) -> list[pikepdf.Dictionary]:
    chain: list[pikepdf.Dictionary] = [widget]
    seen_chain: set[tuple[int, int]] = set()
    w_og = _pdf_objgen(widget)
    if w_og[0] > 0:
        seen_chain.add(w_og)

    cur = widget
    while True:
        explicit_parent = cur.get(Name("/Parent"))
        if explicit_parent is not None and not isinstance(explicit_parent, pikepdf.Dictionary):
            raise _WidgetEvidenceUnprovable("malformed /Parent")
        cur_og = _pdf_objgen(cur)
        mapped_parent = reverse_parent_map.get(cur_og) if cur_og[0] > 0 else None
        if explicit_parent is not None and mapped_parent is not None:
            if _pdf_objgen(explicit_parent) != _pdf_objgen(mapped_parent):
                raise _WidgetEvidenceUnprovable("conflicting /Parent and /Kids")
        parent = explicit_parent if explicit_parent is not None else mapped_parent
        if parent is None:
            break
        if len(chain) >= _WIDGET_EVIDENCE_MAX_ANCESTOR_DEPTH:
            raise _WidgetEvidenceUnprovable("widget ancestor depth exceeded")
        p_og = _pdf_objgen(parent)
        if p_og[0] > 0:
            if p_og in seen_chain:
                raise _WidgetEvidenceUnprovable("cyclic /Parent chain")
            seen_chain.add(p_og)
        chain.append(parent)
        cur = parent
    return chain


def _widget_entry_digest(
    widget: pikepdf.Dictionary,
    *,
    acro: pikepdf.Dictionary | None,
    reverse_parent_map: dict[tuple[int, int], pikepdf.Dictionary],
    in_acroform_fields: bool,
    memo: dict[tuple[int, int], tuple[str, int]],
    budget: dict[str, int],
) -> str:
    chain = _widget_ancestor_chain(widget, reverse_parent_map)
    _validate_widget_ap(widget.get(Name("/AP")))

    def hash_obj(value: object) -> str:
        digest, _ = _canonical_pdf_digest(
            value, depth=0, active=set(), memo=memo, budget=budget
        )
        return digest

    h = hashlib.sha256(b"widget:")
    # 0. Whether this widget is reachable from /AcroForm /Fields through /Kids.
    h.update(f"acro_field:{1 if in_acroform_fields else 0};".encode("ascii"))
    # 1. Resolved (inherited) field values and defaults.
    for key in _WIDGET_INHERITED_KEYS:
        resolved = None
        for node in chain:
            candidate = node.get(key)
            if candidate is not None:
                resolved = candidate
                break
        h.update(f"inh:{key}={hash_obj(resolved)};".encode("ascii"))
    for key in _WIDGET_ACROFORM_INHERITED_KEYS:
        resolved = None
        for node in chain:
            candidate = node.get(key)
            if candidate is not None:
                resolved = candidate
                break
        if resolved is None and acro is not None:
            resolved = acro.get(key)
        h.update(f"ainh:{key}={hash_obj(resolved)};".encode("ascii"))

    # 2. Full qualified field name path from root ancestor down to widget.
    h.update(f"path:{len(chain)}:".encode("ascii"))
    for node in reversed(chain):
        h.update(f"{hash_obj(node.get(Name('/T')))};".encode("ascii"))

    # 3. Per-node field attributes along the full ancestor chain.
    h.update(f"chain:{len(chain)}:".encode("ascii"))
    for node in chain:
        for key in _WIDGET_NODE_FIELD_KEYS:
            h.update(f"{key}={hash_obj(node.get(key))};".encode("ascii"))

    # 4. Widget annotation placement, flags, active state, and appearances.
    h.update(b"annot:")
    for key in _WIDGET_ANNOT_KEYS:
        h.update(f"{key}={hash_obj(widget.get(key))};".encode("ascii"))

    return h.hexdigest()


def _page_widget_digest(
    pdf: pikepdf.Pdf,
    page_index: int,
    *,
    acro: pikepdf.Dictionary | None,
    reverse_parent_map: dict[tuple[int, int], pikepdf.Dictionary],
    orphan_candidates: dict[tuple[int, int], list[pikepdf.Dictionary]],
    reachable_field_nodes: set[tuple[int, int]],
) -> str:
    """Compute one signed page's canonical SHA-256 digest of form widgets."""
    page_obj = pdf.pages[page_index].obj
    annots = page_obj.get(Name("/Annots"))
    widgets: list[pikepdf.Dictionary] = []
    if annots is not None:
        if not isinstance(annots, Array):
            raise _WidgetEvidenceUnprovable("malformed page /Annots")
        if len(annots) > _WIDGET_EVIDENCE_MAX_PAGE_ANNOTS:
            raise _WidgetEvidenceUnprovable("page /Annots exceeds limit")
        for annot in annots:
            if not isinstance(annot, pikepdf.Dictionary):
                raise _WidgetEvidenceUnprovable("non-dictionary page annotation")
            if _is_widget_annot(annot):
                widgets.append(annot)
                if len(widgets) > _WIDGET_EVIDENCE_MAX_PAGE_WIDGETS:
                    raise _WidgetEvidenceUnprovable("page widgets exceed limit")

    annot_widget_objgens = {_pdf_objgen(w) for w in widgets if _pdf_objgen(w)[0] > 0}
    page_og = _pdf_objgen(page_obj)
    orphans = [
        node for node in orphan_candidates.get(page_og, [])
        if _pdf_objgen(node) not in annot_widget_objgens
    ]
    if len(widgets) + len(orphans) > _WIDGET_EVIDENCE_MAX_PAGE_WIDGETS:
        raise _WidgetEvidenceUnprovable("page widgets exceed limit")

    memo: dict[tuple[int, int], tuple[str, int]] = {}
    budget = {"objects": 0, "stream_bytes": 0}
    widget_digests = [
        _widget_entry_digest(
            w,
            acro=acro,
            reverse_parent_map=reverse_parent_map,
            in_acroform_fields=(
                _pdf_objgen(w)[0] > 0 and _pdf_objgen(w) in reachable_field_nodes
            ),
            memo=memo,
            budget=budget,
        )
        for w in widgets
    ]
    orphan_digests = [
        _widget_entry_digest(
            o,
            acro=acro,
            reverse_parent_map=reverse_parent_map,
            in_acroform_fields=True,
            memo=memo,
            budget=budget,
        )
        for o in orphans
    ]

    page_hasher = hashlib.sha256(f"{_WIDGET_EVIDENCE_DOMAIN}:".encode("ascii"))
    page_hasher.update(f"widgets:{len(widget_digests)};".encode("ascii"))
    for wd in widget_digests:
        page_hasher.update(wd.encode("ascii"))
        page_hasher.update(b";")
    page_hasher.update(f"orphans:{len(orphan_digests)};".encode("ascii"))
    for od in orphan_digests:
        page_hasher.update(od.encode("ascii"))
        page_hasher.update(b";")

    all_widgets = widgets + orphans
    if all_widgets:
        need_ap_raw = acro.get(Name("/NeedAppearances")) if acro is not None else None
        if need_ap_raw is not None and not isinstance(need_ap_raw, bool):
            raise _WidgetEvidenceUnprovable("malformed /NeedAppearances")
        need_ap = bool(need_ap_raw)
        sig_flags = acro.get(Name("/SigFlags")) if acro is not None else None
        sig_digest, _ = _canonical_pdf_digest(
            sig_flags, depth=0, active=set(), memo=memo, budget=budget
        )
        page_hasher.update(f"need_ap:{1 if need_ap else 0};sig_flags:{sig_digest};".encode("ascii"))
        if acro is not None and (need_ap or any(_widget_needs_acro_dr(w) for w in all_widgets)):
            dr_digest, _ = _canonical_pdf_digest(
                acro.get(Name("/DR")), depth=0, active=set(), memo=memo, budget=budget
            )
            page_hasher.update(f"dr:{dr_digest};".encode("ascii"))

    return page_hasher.hexdigest()


def _evidence_widget_fingerprints(
    pdf: pikepdf.Pdf,
    session: dict,
) -> dict[str, str]:
    """Bind live signed pages to canonical SHA-256 digests of interactive form widgets.

    Content-only renders and native text hashes intentionally exclude /Annots so
    editable LedgerPDF workpaper marks do not disturb source-page identity. That
    leaves AcroForm /Widget annotations (form values, inherited field values,
    checkbox states, and widget appearance streams) unprotected unless measured
    separately. Ordinary non-widget annotations are ignored. No raw form values
    are stored; only SHA-256 digests per live signed page are emitted, and any
    unprovable or out-of-bounds page is omitted so reopen fails conservatively.
    """
    targets = _signed_page_ids(session)
    if not targets:
        return {}
    pages = session.get("pages", [])
    if not isinstance(pages, list):
        return {}
    counts: dict[str, int] = {}
    for entry in pages:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            pid = entry["id"]
            if pid in targets:
                counts[pid] = counts.get(pid, 0) + 1
    wanted = [
        (i, entry["id"])
        for i, entry in enumerate(pages)
        if isinstance(entry, dict) and counts.get(entry.get("id")) == 1
    ]
    if not wanted:
        return {}

    try:
        signed_page_objgens = {
            _pdf_objgen(pdf.pages[i].obj)
            for i, _ in wanted
            if 0 <= i < len(pdf.pages) and _pdf_objgen(pdf.pages[i].obj)[0] > 0
        }
        acro, reverse_parent_map, orphan_candidates, reachable_field_nodes = _collect_acroform_index(
            pdf, signed_page_objgens
        )
    except Exception:
        return {}

    result: dict[str, str] = {}
    for i, pid in wanted:
        if not 0 <= i < len(pdf.pages):
            continue
        try:
            digest = _page_widget_digest(
                pdf,
                i,
                acro=acro,
                reverse_parent_map=reverse_parent_map,
                orphan_candidates=orphan_candidates,
                reachable_field_nodes=reachable_field_nodes,
            )
            if _is_sha256_hex(digest):
                result[pid] = digest
        except Exception:
            continue
    return result


def _evidence_text_fingerprints(
    pdf: pikepdf.Pdf,
    session: dict,
    *,
    _pdf_bytes: bytes | None = None,
) -> dict[str, str]:
    """Bind evidence pages to printed text and positions across portable save/reopen.

    The page grid alone cannot distinguish two statements of the same size.
    Check only pages carrying source figures or named by a section sign-off.
    Compression and object numbers do not affect the extracted text, and newly
    drawn tape annotations do not enter PDFium's page text.
    """
    targets = _evidence_page_ids(session)
    wanted = [(i, p["id"]) for i, p in enumerate(session.get("pages", [])) if p["id"] in targets]
    if not wanted:
        return {}
    import pypdfium2 as pdfium

    data = _pdf_snapshot_bytes(pdf) if _pdf_bytes is None else _pdf_bytes
    result = {}
    with pdfium.PdfDocument(data) as document:
        for i, pid in wanted:
            if i >= len(document):
                continue
            page = document[i]
            text = page.get_textpage()
            try:
                digest = hashlib.sha256(text.get_text_bounded().encode("utf-8"))
                for char in range(text.count_chars()):
                    digest.update(("%.3f,%.3f,%.3f,%.3f;" % tuple(text.get_charbox(char))).encode("ascii"))
                result[pid] = digest.hexdigest()
            finally:
                text.close()
                page.close()
    return result


def _evidence_edit_revisions(pdf: pikepdf.Pdf) -> dict[str, str]:
    """Read cumulative page edits, including older single-image records."""
    record = pdf.Root.get(Name("/WPT_EditCopy"))
    if record is None:
        return {}
    encoded = record.get(Name("/EvidenceRevisions"))
    if encoded is not None:
        try:
            if len(str(encoded)) > 500_000:
                raise ValueError
            revisions = json.loads(str(encoded))
            if (not isinstance(revisions, dict) or len(revisions) > 5000 or
                    any(not isinstance(key, str) or not key or not isinstance(value, str) or
                        len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
                        for key, value in revisions.items())):
                raise ValueError
            return revisions
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("The saved evidence edit history is damaged.") from exc
    if str(record.get(Name("/Kind"), "")) != "image":
        return {}
    page_id = str(record.get(Name("/PageId"), ""))
    if not page_id:
        return {}
    parts = [str(record.get(Name(key), "")) for key in
             ("/ParentSha256", "/TargetId", "/EditedAt", "/PageId")]
    if not all(parts):
        return {}
    revision = hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {page_id: revision}


def _linked_page_ids(session: dict) -> set[str]:
    addends = {entry["source"]["page"] for tape in session.get("tapes", [])
            if isinstance(tape, dict) for entry in tape.get("entries", [])
            if isinstance(entry, dict) and isinstance(entry.get("source"), dict)
            and isinstance(entry["source"].get("page"), str)}
    stated = {tape["footing"]["statedSource"]["page"]
              for tape in session.get("tapes", []) if isinstance(tape, dict)
              and isinstance(tape.get("footing"), dict)
              and isinstance(tape["footing"].get("statedSource"), dict)
              and isinstance(tape["footing"]["statedSource"].get("page"), str)}
    return addends | stated


def _signed_page_ids(session: dict) -> set[str]:
    """Live pages named by any section sign-off, with or without a linked tape.

    Removed pages stay in a sign-off as history; they have no printed text to
    measure and are already reported by the renderer as a changed section.
    """
    signoffs = session.get("sectionSignoffs")
    if not isinstance(signoffs, list):
        return set()
    named = {page["id"] for record in signoffs if isinstance(record, dict)
             and isinstance(record.get("pages"), list) for page in record["pages"]
             if isinstance(page, dict) and isinstance(page.get("id"), str)}
    live = {page["id"] for page in session.get("pages", [])
            if isinstance(page, dict) and isinstance(page.get("id"), str)}
    return named & live


def _evidence_page_ids(session: dict) -> set[str]:
    """Every page whose evidence identity must be re-proven on reopen."""
    return _linked_page_ids(session) | _signed_page_ids(session)


# -------------------------------------------------------------------- writing


def _new_spec(pdf: pikepdf.Pdf, data: bytes) -> pikepdf.AttachedFileSpec:
    spec = pikepdf.AttachedFileSpec(
        pdf,
        data,
        mime_type="application/json",
        description="LedgerPDF editable session",
    )
    spec.obj[Name("/AFRelationship")] = Name("/Source")
    spec.obj[Name("/UF")] = String(PAYLOAD_NAME)
    return spec


def _append_af(pdf: pikepdf.Pdf, owner: pikepdf.Object, spec_obj: pikepdf.Object) -> None:
    """Add a file spec to an owner's /AF (associated files) array."""
    existing = owner.get(Name("/AF"))
    if existing is None:
        owner[Name("/AF")] = pdf.make_indirect(Array([spec_obj]))
    else:
        existing.append(spec_obj)


def embed_session(pdf: pikepdf.Pdf, session: dict) -> int:
    """Write the session into `pdf` at both anchors. Returns the payload size.

    Called during export, before the document is saved.
    """
    _validate_saved_findings(session)
    if _signed_page_ids(session):
        _sync_acroform_appearances_if_needed(pdf)
    ids = [page.get("id") if isinstance(page, dict) else None for page in session.get("pages") or []]
    # Only a save that names every page can later tell that one was replaced.
    named = len(ids) == len(pdf.pages) and all(isinstance(pid, str) for pid in ids)
    page_token = secrets.token_hex(16) if named else ""
    stamp_page_ids(pdf, ids if named else None, page_token)
    data = _envelope_bytes(session, pdf, page_token)

    # Anchor 1 — document level. Visible in Acrobat's attachment pane, which is
    # why an editor that drops it breaks its own feature.
    catalog_spec = _new_spec(pdf, data)
    pdf.attachments[PAYLOAD_NAME] = catalog_spec
    _append_af(pdf, pdf.Root, pdf.attachments[PAYLOAD_NAME].obj)

    # Anchor 2 — page level. Survives an editor that rebuilds the document from
    # its pages, because the page dictionary is what gets carried along.
    _append_af(pdf, pdf.pages[0].obj, _new_spec(pdf, data).obj)

    return len(data)


# -------------------------------------------------------------------- reading


def _read_catalog_attachment(pdf: pikepdf.Pdf) -> bytes | None:
    try:
        if PAYLOAD_NAME not in pdf.attachments:
            return None
    except Exception:
        return None
    try:
        return bytes(pdf.attachments[PAYLOAD_NAME].get_file().read_bytes())
    except Exception:
        return b""  # The named attachment exists but failed to decode.


def _read_page_attachment(pdf: pikepdf.Pdf) -> bytes | None:
    try:
        for page in pdf.pages:
            for spec in page.obj.get(Name("/AF")) or []:
                name = str(spec.get(Name("/UF")) or spec.get(Name("/F")) or "")
                if name == PAYLOAD_NAME:
                    try:
                        return bytes(spec[Name("/EF")][Name("/F")].read_bytes())
                    except Exception:
                        return b""
        return None
    except Exception:
        return None


def read_session(pdf: pikepdf.Pdf) -> dict:
    """Recover the session from a binder and report what is trustworthy.

    Never raises for an absent or damaged payload — a binder with no session is
    an ordinary PDF someone imported, which is a normal thing to open, not an
    error. The caller decides what to do with `found=False`.
    """
    # Two anchors exist so that one surviving copy is enough. Each is parsed on
    # its own: a truncated or hash-failed document-level payload used to end
    # the search while an intact page-level copy sat unused, which turned a
    # recoverable binder into "no session" — and a plain-PDF reopen strips its
    # marks on the next save.
    candidates = [
        ("document", _read_catalog_attachment(pdf)),
        ("page", _read_page_attachment(pdf)),
    ]
    present = [(anchor, raw) for anchor, raw in candidates if raw is not None]
    if not present:
        flattened = is_flattened_copy(pdf)
        return {
            "found": False,
            "reason": (
                "LedgerPDF flattened copy — marks are permanent page content"
                if flattened
                else "no embedded session"
            ),
            "flattened": flattened,
        }

    parsed: list[dict] = []
    reasons: list[str] = []
    for anchor, raw in present:
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            reasons.append(f"{anchor}: embedded session was unreadable: {exc}")
            continue
        session = envelope.get("session") if isinstance(envelope, dict) else None
        if session is None:
            reasons.append(f"{anchor}: embedded session envelope had no session")
            continue
        if envelope.get("wpt_session_version") != SESSION_ENVELOPE_VERSION:
            reasons.append(f"{anchor}: unsupported embedded session envelope version")
            continue
        body = json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")
        parsed.append(
            {
                "anchor": anchor,
                "payload_intact": hashlib.sha256(body).hexdigest() == envelope.get("payload_sha256"),
                "envelope": envelope,
                "session": session,
            }
        )
    if not parsed:
        return {"found": True, "payload_intact": False, "reason": "; ".join(reasons)}

    # A matching envelope checksum alone does not establish a graphic asset's
    # identity. Try the redundant anchor if the first candidate is unusable.
    best = parsed[0]
    for candidate in parsed:
        if candidate["payload_intact"]:
            try:
                _validate_saved_findings(candidate["session"])
                candidate["session"] = normalized_graphic_state(candidate["session"])
            except (ValueError, OSError, TypeError, AttributeError, OverflowError, Image.DecompressionBombError):
                candidate["payload_intact"] = False
                continue
            best = candidate
            break
    envelope = best["envelope"]
    recorded = (envelope.get("binder_fingerprint") or {}).get("sha256")
    # Follow each page to where another program moved it, so its marks stay on it.
    saved_order = _page_order_from_stamps(pdf, envelope) if best["payload_intact"] else None
    pages_reordered = bool(saved_order) and saved_order != sorted(saved_order)
    if pages_reordered:
        saved_pages = best["session"]["pages"]
        best["session"] = {**best["session"], "pages": [saved_pages[index] for index in saved_order]}
    actual = page_geometry_fingerprint(pdf, saved_order)
    # Pages were replaced or repeated: say which sheets are still known, so the
    # caller keeps marks off the others.
    page_ids = _page_ids_in_file(pdf, envelope) if saved_order == [] else None
    in_file = best["session"]
    if page_ids is not None:
        saved_by_id = {page["id"]: page for page in in_file["pages"] if isinstance(page, dict) and "id" in page}
        in_file = {**in_file, "pages": [saved_by_id[pid] if pid else {"id": f"unknown page {index}"}
                                        for index, pid in enumerate(page_ids)]}
    changed_evidence_page_ids: list[str] = []
    changed_linked_page_ids: list[str] = []
    if best["payload_intact"]:
        linked = _linked_page_ids(best["session"])
        signed = _signed_page_ids(best["session"])
        targets = linked | signed
        has_visual_evidence = bool(signed) and EVIDENCE_SIGNED_VISUAL_KEY in envelope
        has_widget_evidence = bool(signed) and EVIDENCE_SIGNED_WIDGET_KEY in envelope
        has_live_targets = any(
            isinstance(page, dict) and page.get("id") in targets
            for page in best["session"].get("pages", [])
        )
        pdf_bytes: bytes | None = None
        if has_live_targets:
            try:
                pdf_bytes = _pdf_snapshot_bytes(pdf)
            except Exception:
                pdf_bytes = None
        expected = envelope.get("evidence_text_v1", {})
        # An older envelope measured linked pages only. Its signed pages are
        # checked where a hash exists and otherwise by the edit map below, so
        # an unchanged existing binder does not reopen with stale sign-offs.
        text_targets = linked | (signed if envelope.get(EVIDENCE_SIGNED_KEY) is True else
                                 {pid for pid in signed if isinstance(expected, dict) and pid in expected})
        if pdf_bytes is not None:
            measured = _evidence_text_fingerprints(pdf, in_file, _pdf_bytes=pdf_bytes)
        else:
            measured = {}
        # Missing envelope evidence on a claimed linked page fails closed for
        # that jump, while the intact editable session and its review record
        # remain available. Old binders without linked pages have no targets.
        if not isinstance(expected, dict):
            changed = set(targets)
        else:
            changed = {
                pid for pid in text_targets if not isinstance(expected.get(pid), str)
                or expected[pid] != measured.get(pid)
            }
        # Signed pages also carry bounded content-only visual digests so
        # external raster or artwork changes without a LedgerPDF edit record
        # cannot retain sign-off silently. Prior envelopes written before
        # visual evidence shipped lack this key, continue using their text and
        # edit-history proofs, and migrate automatically on the next save.
        if has_visual_evidence:
            expected_visual = envelope.get(EVIDENCE_SIGNED_VISUAL_KEY)
            if not isinstance(expected_visual, dict) or pdf_bytes is None:
                changed |= signed
            else:
                measured_visual = _evidence_visual_fingerprints(
                    pdf, in_file, _pdf_bytes=pdf_bytes
                )
                for pid in signed:
                    want = expected_visual.get(pid)
                    got = measured_visual.get(pid)
                    if not _is_sha256_hex(want) or not _is_sha256_hex(got) or want != got:
                        changed.add(pid)
        # Signed pages also carry canonical digests of interactive form widgets
        # (values, inherited parent values, checkbox states, and appearances)
        # while keeping ordinary editable workpaper annotations separate.
        # Prior envelopes written before widget evidence shipped lack this key,
        # continue using their existing proofs, and migrate on the next save.
        if has_widget_evidence:
            expected_widgets = envelope.get(EVIDENCE_SIGNED_WIDGET_KEY)
            if not isinstance(expected_widgets, dict):
                changed |= signed
            else:
                measured_widgets = _evidence_widget_fingerprints(pdf, in_file)
                for pid in signed:
                    want = expected_widgets.get(pid)
                    got = measured_widgets.get(pid)
                    if not _is_sha256_hex(want) or not _is_sha256_hex(got) or want != got:
                        changed.add(pid)
        # Native-text hashes cannot see changed image pixels. The cumulative
        # edit map also keeps earlier page edits when a later edit replaces the
        # immediate-parent provenance record. Source fingerprints in each tape
        # row remain the authority for whether that row has been relinked.
        expected_edits = envelope.get("evidence_edit_v2",
                                      envelope.get("evidence_image_edit_v1", {}))
        try:
            measured_edits = _evidence_edit_revisions(pdf)
        except ValueError:
            measured_edits = None
        if not isinstance(expected_edits, dict) or measured_edits is None:
            changed = set(targets)
        else:
            changed |= {pid for pid in targets if expected_edits.get(pid) != measured_edits.get(pid)}
        # Every changed evidence page gets a new identity on reopen, which is
        # what turns an affected sign-off from current to changed. Only the
        # linked subset disables source jumps.
        changed_evidence_page_ids = sorted(changed)
        changed_linked_page_ids = sorted(changed & linked)

    return {
        "found": True,
        "anchor": best["anchor"],
        "payload_intact": best["payload_intact"],
        "geometry_matches": recorded == actual and saved_order != [],
        "pages_reordered": pages_reordered,
        "recorded_fingerprint": recorded,
        "actual_fingerprint": actual,
        "changed_evidence_page_ids": changed_evidence_page_ids,
        "changed_linked_evidence_page_ids": changed_linked_page_ids,
        "written_by": envelope.get("written_by"),
        **({"page_ids": page_ids} if page_ids is not None else {}),
        **({"session": best["session"]} if best["payload_intact"] else {}),
    }


def is_flattened_copy(pdf: pikepdf.Pdf) -> bool:
    """Whether this is a LedgerPDF distribution copy with permanent marks.

    New copies carry an explicit catalog flag. Releases before that flag still
    identify themselves mechanically: every flattened appearance is installed
    as a page XObject whose resource name starts with ``/WptM``. Checking that
    signature is what lets a current app explain an older flattened file — in
    particular, a copy already handed to someone before this safeguard shipped.

    This is intentionally detection, not recovery. Flattening removes the
    structured session and paints each mark into page content; no note text or
    editable coordinates can be reconstructed from this marker.
    """
    try:
        if bool(pdf.Root.get(WPT_FLATTENED, False)):
            return True
    except (AttributeError, TypeError, ValueError):
        pass

    for page in pdf.pages:
        try:
            resources = page.obj.get(Name("/Resources"))
            xobjects = resources.get(Name("/XObject")) if resources is not None else None
            if xobjects is not None and any(
                str(name).startswith("/WptM") for name in xobjects.keys()
            ):
                return True
        except (AttributeError, TypeError, ValueError):
            continue
    return False


# ------------------------------------------------------------------ stripping


def preserve_source_annotations(pdf: pikepdf.Pdf) -> None:
    """Retain imported LedgerPDF marks when this binder later reopens.

    Call after assembling source pages and before adding the current session's
    annotations. Move editable ownership metadata to provenance keys, keeping
    appearance, content and author untouched. Older engines also leave these
    annotations alone because neither of their cleanup identifiers remains.
    """
    for page in pdf.pages:
        for annot in page.obj.get(Name.Annots) or []:
            if not isinstance(annot, pikepdf.Dictionary):
                continue
            if WPT_DATA in annot:
                annot[WPT_SOURCE_DATA] = annot[WPT_DATA]
                del annot[WPT_DATA]
            name = str(annot.get(Name.NM, ""))
            if annot.get(Name.Subtype, None) == Name.Link and name.startswith("wpt-link-"):
                annot[WPT_SOURCE_NAME] = annot[Name.NM]
                annot[Name.NM] = String(f"source-{name}")


def strip_wpt_annotations(pdf: pikepdf.Pdf) -> int:
    """Remove annotations this application wrote. Returns how many went.

    clean_copy removes the previous editable generation before the app renders
    it or reuses its pages as export sources. Our marks are re-drawn from the
    session each time, so they must come off before that interactive layer.

    Identified by `/WPT_Data`, which only our own annotations carry. LedgerPDF
    versions through 0.2.1 omitted that marker from generated links, so their
    reserved `wpt-link-` annotation name is also recognized during cleanup.
    Imported LedgerPDF annotations have their original metadata moved to
    provenance keys during export, so neither cleanup identifier remains.

    Flattened marks cannot be removed by anything, because flattening paints
    them into the page content on purpose. That is why the working file is never
    flattened; flattening is for the copy that leaves the firm.
    """
    removed = 0
    for page in pdf.pages:
        annots = page.obj.get(Name("/Annots"))
        if annots is None:
            continue
        keep = []
        for annot in annots:
            try:
                is_legacy_link = (
                    annot.get(Name.Subtype, None) == Name.Link
                    and str(annot.get(Name.NM, "")).startswith("wpt-link-")
                )
                is_ours = WPT_DATA in annot or is_legacy_link
            except Exception:
                is_ours = False
            if is_ours:
                removed += 1
            else:
                keep.append(annot)
        if len(keep) == len(annots):
            continue
        if keep:
            page.obj[Name("/Annots")] = pdf.make_indirect(Array(keep))
        else:
            del page.obj[Name("/Annots")]
    return removed


def strip_embedded_session(pdf: pikepdf.Pdf) -> None:
    """Remove the embedded session from both anchors.

    Used for the flattened distribution copy: a binder that leaves the firm
    carries the marks as ink and nothing that can be reopened and edited.
    """
    def is_ours(spec: pikepdf.Object) -> bool:
        # Deleting the /Names entry first leaves the /AF array pointing at a
        # null object, so a dangling entry is also ours to remove -- and is
        # never something worth keeping regardless.
        if spec is None or getattr(spec, "is_null", False):
            return True
        try:
            name = str(spec.get(Name("/UF")) or spec.get(Name("/F")) or "")
        except AttributeError:
            return True
        return name == PAYLOAD_NAME

    def prune(owner: pikepdf.Object) -> None:
        af = owner.get(Name("/AF"))
        if af is None:
            return
        keep = [spec for spec in af if not is_ours(spec)]
        if keep:
            owner[Name("/AF")] = pdf.make_indirect(Array(keep))
        else:
            del owner[Name("/AF")]

    # Prune the references before removing the attachment itself, so nothing
    # is inspecting an object that has already been unlinked.
    prune(pdf.Root)
    for page in pdf.pages:
        prune(page.obj)

    try:
        if PAYLOAD_NAME in pdf.attachments:
            del pdf.attachments[PAYLOAD_NAME]
    except Exception:
        pass


def read_version(path: str) -> tuple[bytes, str]:
    """One version of a file and its digest. The pages are read from these bytes, never the path again."""
    data = Path(path).read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _restore_cropped_pages(pdf: pikepdf.Pdf) -> list[int]:
    """Show pages cropped inside the binder whole again, and say which (0-based).

    The app applies the crop itself from the session, so it can still be changed
    or removed after a reopen. Only an intact session whose page geometry nobody
    has changed can say what the whole page was; otherwise the page stays as it is.
    Pages another program moved are followed to their new place first.
    """
    for raw in (_read_catalog_attachment(pdf), _read_page_attachment(pdf)):
        try:
            envelope = json.loads(raw.decode("utf-8")) if raw is not None else None
            session = envelope["session"]
            pages = session["pages"]
            body = json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if (envelope.get("wpt_session_version") != SESSION_ENVELOPE_VERSION or
                    hashlib.sha256(body).hexdigest() != envelope.get("payload_sha256") or
                    len(pages) != len(pdf.pages)):
                continue
            recorded = (envelope.get("binder_fingerprint") or {}).get("sha256")
            _validate_page_crops(pages, session.get("formatVersion", 0))
        except (UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError):
            continue
        order = _page_order_from_stamps(pdf, envelope)
        if order == [] or recorded != page_geometry_fingerprint(pdf, order):
            return []
        if order:
            pages = [pages[index] for index in order]
        cropped = [index for index, page in enumerate(pages) if page.get("crop") is not None]
        for index in cropped:
            uncrop_page_object(pdf.pages[index].obj, pages[index]["crop"], int(pages[index].get("rotate") or 0))
        return cropped
    return []


def clean_copy(source: str, destination: str, expected_sha256: str | None = None) -> dict:
    """Write `source` to `destination` with our marks and session removed.

    This is what the app renders from after opening a binder. The saved binder
    carries our marks as real PDF annotations so that any viewer displays them;
    the app draws its own interactive layer on top from the session, so it needs
    the pages *without* them or every mark would appear twice.

    A page cropped inside the binder is written whole again; `uncropped_pages`
    lists those pages, and the app shows their crop from the session.

    Annotations from the client's original PDF are preserved and still render,
    which is the behaviour the app has always had for source files.

    With `expected_sha256`, a file that no longer holds the bytes the session was
    read from is refused, so marks and pages always come from one version. The
    same binder always gives the same bytes, which is how recovery knows them.
    """
    absolute = os.path.abspath(destination)
    directory = os.path.dirname(absolute)
    fd, temporary = tempfile.mkstemp(
        dir=directory,
        prefix=f".{os.path.basename(absolute)}.",
        suffix=".tmp",
    )
    try:
        # mkstemp is exclusive and owner-only. Saving through the already-open
        # descriptor preserves that mode and prevents a pre-planted symlink from
        # redirecting the client-data copy somewhere else.
        os.chmod(temporary, 0o600)
        with os.fdopen(fd, "w+b") as output:
            fd = -1
            data, digest = read_version(source)
            if expected_sha256 is not None and digest != expected_sha256:
                raise ValueError("Another program changed this binder while it was opening. Open it again.")
            with pikepdf.open(io.BytesIO(data)) as pdf:
                uncropped = _restore_cropped_pages(pdf)
                removed = strip_wpt_annotations(pdf)
                strip_embedded_session(pdf)
                pdf.save(output, deterministic_id=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, absolute)
        # Explicit for existing destinations and unusual umasks/filesystems.
        os.chmod(absolute, 0o600)
        try:
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            # Windows and some network filesystems do not fsync directories.
            pass
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return {"path": destination, "annotations_removed": removed, "uncropped_pages": uncropped}
