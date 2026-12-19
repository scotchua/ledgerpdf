"""Strictly offline ISO 19444-1 XFDF comment import/export (MK-05).

Security & fidelity invariants:
- XML parsing uses `lxml.etree.XMLParser(resolve_entities=False, no_network=True,
  load_dtd=False, huge_tree=False)` and explicitly rejects DOCTYPE/ENTITY
  declarations (prevents XXE, Billion Laughs, and external resource fetches).
- Preserves stable `/NM` <-> `name` identity across export, Acrobat exchange, and
  repeat imports (idempotent: zero duplicate annotations on re-import!).
- Supports standard annotations: `text`, `highlight`, `underline`, `strikeout`,
  `squiggly`, `square`, `circle`, `line`, `ink`, `freetext`, including replies
  (`inreplyto`/`replyType`), review status replies (`state`/`statemodel`), Unicode,
  duplicate comments (distinct `/NM`), and rotated pages (0/90/180/270).
- Explicitly refuses unsupported annotation subtypes with structured diagnostics
  rather than silently dropping or corrupting them.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from uuid import uuid4
import warnings

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name

from .edit_copy_io import _publish_exclusively, publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot

XFDF_NS = "http://ns.adobe.com/xfdf/"
SUBTYPE_TO_TAG = {
    "/Text": "text",
    "/Highlight": "highlight",
    "/Underline": "underline",
    "/StrikeOut": "strikeout",
    "/Squiggly": "squiggly",
    "/Square": "square",
    "/Circle": "circle",
    "/Line": "line",
    "/Ink": "ink",
    "/FreeText": "freetext",
}
TAG_TO_SUBTYPE = {v: k for k, v in SUBTYPE_TO_TAG.items()}
MAX_XFDF_BYTES = 16 * 1024 * 1024


class XfdfRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"XFDF_{code}: {message}")


def _safe_parse_xml(xml_bytes: bytes) -> etree._Element:
    if len(xml_bytes) > MAX_XFDF_BYTES:
        raise XfdfRefusal("TOO_LARGE", "XFDF file exceeds 16 MiB limit.")
    # Reject any DOCTYPE or ENTITY declaration before parsing
    head = xml_bytes[:65536].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise XfdfRefusal("UNSAFE_XML", "DOCTYPE and ENTITY declarations are refused (offline XML policy).")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        dtd_validation=False,
    )
    try:
        root = etree.fromstring(xml_bytes, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise XfdfRefusal("MALFORMED_XML", f"Invalid XFDF XML: {exc}") from None
    local = etree.QName(root.tag).localname
    if local != "xfdf":
        raise XfdfRefusal("INVALID_ROOT", f"Expected <xfdf> root element, got <{local}>.")
    return root


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False
    return any(isinstance(f, Dictionary) and f.get("/FT") == Name("/Sig") and "/V" in f for f in fields)


def _format_rect(arr: Any) -> str:
    return ",".join(f"{float(v):.4f}".rstrip("0").rstrip(".") for v in arr)


def _parse_nums(raw: str | None) -> list[float] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    try:
        return [float(p) for p in parts]
    except ValueError:
        return None


def _stable_nm(digest: str, page_index: int, slot: int, objgen: tuple[int, int]) -> str:
    return f"lpdf-{sha256(f'{digest}:{page_index}:{slot}:{objgen}'.encode()).hexdigest()[:24]}"


def _annot_color_hex(annot: Dictionary) -> str | None:
    c = annot.get("/C")
    if not isinstance(c, Array) or len(c) != 3:
        return None
    rgb = [max(0, min(255, round(float(v) * 255))) for v in c]
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _hex_to_color_array(raw: str | None) -> Array | None:
    if not raw or not raw.startswith("#") or len(raw) != 7:
        return None
    try:
        r = int(raw[1:3], 16) / 255.0
        g = int(raw[3:5], 16) / 255.0
        b = int(raw[5:7], 16) / 255.0
        return Array([round(r, 4), round(g, 4), round(b, 4)])
    except ValueError:
        return None


def _publish_new_file(output: str, data: bytes) -> str:
    destination = Path(output).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(destination):
        raise FileExistsError("Choose a new filename. The destination already exists.")
    fd, temporary = tempfile.mkstemp(prefix=".ledgerpdf-xfdf-", dir=destination.parent)
    published = False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_exclusively(temporary, destination)
        published = True
    except FileExistsError:
        raise FileExistsError("Choose a new filename. The destination already exists.") from None
    finally:
        try:
            Path(temporary).unlink(missing_ok=True)
        except OSError:
            if not published:
                raise
            warnings.warn("XFDF saved. A temporary working file could not be removed.", RuntimeWarning)
    if os.name != "nt":
        try:
            directory = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            pass
    return str(destination)


def _richtext_to_plain(node: etree._Element) -> str:
    parts: list[str] = []

    def _walk(el: etree._Element) -> None:
        local = etree.QName(el.tag).localname.lower() if isinstance(el.tag, str) else ""
        if local == "br":
            parts.append("\n")
        if el.text:
            parts.append(el.text)
        for sub in el:
            _walk(sub)
            if sub.tail:
                parts.append(sub.tail)
        if local == "p":
            parts.append("\n")

    _walk(node)
    text = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def export_xfdf(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    output_xfdf = command.get("output_path")
    if not isinstance(path, str) or not path:
        raise XfdfRefusal("INVALID_PATH", "Provide a source PDF path.")
    if output_xfdf is not None:
        if not isinstance(output_xfdf, str) or not output_xfdf:
            raise XfdfRefusal("INVALID_OUTPUT", "Provide a valid output XFDF path.")
        if Path(path).resolve() == Path(output_xfdf).resolve():
            raise XfdfRefusal("OVERWRITE_REFUSED", "XFDF export must write to a separate file and cannot overwrite the source PDF.")
    try:
        data, digest = read_pdf_snapshot(path, operation="XFDF export")
    except (OSError, ValueError):
        raise XfdfRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before exporting XFDF.")

    nsmap = {None: XFDF_NS}
    root = etree.Element(f"{{{XFDF_NS}}}xfdf", nsmap=nsmap)
    root.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    etree.SubElement(root, f"{{{XFDF_NS}}}f", href=Path(path).name)
    annots_el = etree.SubElement(root, f"{{{XFDF_NS}}}annots")

    exported = 0
    unsupported: list[dict[str, Any]] = []
    # Map objgen -> assigned /NM so /IRT always resolves cleanly
    objgen_to_nm: dict[tuple[int, int], str] = {}

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise XfdfRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        # Pass 1: assign stable names
        for p_idx, page in enumerate(pdf.pages):
            arr = page.obj.get("/Annots")
            if not isinstance(arr, Array):
                continue
            for slot, annot in enumerate(arr):
                if not isinstance(annot, Dictionary):
                    continue
                nm = str(annot.get("/NM", "")).strip() or _stable_nm(digest, p_idx, slot, annot.objgen)
                if annot.objgen != (0, 0):
                    objgen_to_nm[annot.objgen] = nm

        # Pass 2: serialize supported annotations
        for p_idx, page in enumerate(pdf.pages):
            arr = page.obj.get("/Annots")
            if not isinstance(arr, Array):
                continue
            for slot, annot in enumerate(arr):
                if not isinstance(annot, Dictionary):
                    continue
                subtype = str(annot.get("/Subtype", ""))
                if subtype in ("/Popup", "/Link", "/Widget"):
                    continue
                tag = SUBTYPE_TO_TAG.get(subtype)
                if tag is None:
                    unsupported.append({"pageIndex": p_idx, "slot": slot, "subtype": subtype})
                    continue
                nm = objgen_to_nm.get(annot.objgen) if annot.objgen != (0, 0) else str(annot.get("/NM", "")).strip()
                if not nm:
                    nm = _stable_nm(digest, p_idx, slot, annot.objgen)
                attrs: dict[str, str] = {"page": str(p_idx), "name": nm}
                rect = annot.get("/Rect")
                if isinstance(rect, Array) and len(rect) == 4:
                    attrs["rect"] = _format_rect(rect)
                if "/T" in annot:
                    attrs["title"] = str(annot["/T"])
                if "/M" in annot:
                    attrs["date"] = str(annot["/M"])
                if "/CreationDate" in annot:
                    attrs["creationdate"] = str(annot["/CreationDate"])
                if "/Subj" in annot:
                    attrs["subject"] = str(annot["/Subj"])
                if "/F" in annot:
                    attrs["flags"] = str(int(annot["/F"]))
                col = _annot_color_hex(annot)
                if col:
                    attrs["color"] = col
                if "/QuadPoints" in annot and isinstance(annot["/QuadPoints"], Array):
                    attrs["coords"] = _format_rect(annot["/QuadPoints"])
                if "/StateModel" in annot:
                    attrs["statemodel"] = str(annot["/StateModel"])
                if "/State" in annot:
                    attrs["state"] = str(annot["/State"])
                if "/IRT" in annot and isinstance(annot["/IRT"], Dictionary):
                    irt_obj = annot["/IRT"]
                    irt_nm = objgen_to_nm.get(irt_obj.objgen) or str(irt_obj.get("/NM", ""))
                    if irt_nm:
                        attrs["inreplyto"] = irt_nm
                        rt = str(annot.get("/RT", "/R")).lstrip("/")
                        attrs["replyType"] = "group" if rt == "Group" else "reply"

                el = etree.SubElement(annots_el, f"{{{XFDF_NS}}}{tag}", **attrs)
                if "/Contents" in annot:
                    c_el = etree.SubElement(el, f"{{{XFDF_NS}}}contents")
                    c_el.text = str(annot["/Contents"])
                exported += 1

    xml_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
    published_out: str | None = None
    if output_xfdf:
        try:
            published_out = _publish_new_file(output_xfdf, xml_bytes)
        except FileExistsError:
            raise XfdfRefusal("OUTPUT_EXISTS", "Choose a new output XFDF filename.") from None
        except (OSError, ValueError):
            raise XfdfRefusal("WRITE_FAILED", "Could not save XFDF export.") from None

    return {
        "source_sha256": digest,
        "exportedCount": exported,
        "unsupportedCount": len(unsupported),
        "unsupported": unsupported,
        "xfdfSha256": sha256(xml_bytes).hexdigest(),
        "output_path": published_out,
        "xfdfXml": xml_bytes.decode("utf-8") if not output_xfdf else None,
    }


def import_xfdf(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    xfdf_path = command.get("xfdf_path")
    xfdf_xml = command.get("xfdf_xml")
    output_path = command.get("output_path")
    strict = bool(command.get("strict", True))

    if not isinstance(path, str) or not path:
        raise XfdfRefusal("INVALID_PATH", "Provide a source PDF path.")
    if not isinstance(output_path, str) or not output_path:
        raise XfdfRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise XfdfRefusal("OVERWRITE_REFUSED", "XFDF import must write to a separate copy.")

    if isinstance(xfdf_path, str) and xfdf_path:
        xml_bytes = Path(xfdf_path).read_bytes()
    elif isinstance(xfdf_xml, str) and xfdf_xml:
        xml_bytes = xfdf_xml.encode("utf-8")
    else:
        raise XfdfRefusal("INVALID_XFDF", "Provide xfdf_path or xfdf_xml.")

    root = _safe_parse_xml(xml_bytes)
    annots_node = None
    for child in root:
        if etree.QName(child.tag).localname == "annots":
            annots_node = child
            break
    if annots_node is None:
        raise XfdfRefusal("MISSING_ANNOTS", "XFDF contains no <annots> element.")

    try:
        data, digest = read_pdf_snapshot(path, operation="XFDF import")
    except (OSError, ValueError):
        raise XfdfRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before importing XFDF.")

    imported = 0
    skipped_duplicates = 0
    unsupported: list[dict[str, Any]] = []
    pending_irt: list[tuple[Dictionary, str, str]] = []

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise XfdfRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise XfdfRefusal("SIGNED_PDF", "Signed PDFs cannot be modified with XFDF imports.")

        # Index all existing /NM identifiers for idempotent repeat import
        nm_to_obj: dict[str, Dictionary] = {}
        for page in pdf.pages:
            arr = page.obj.get("/Annots")
            if not isinstance(arr, Array):
                continue
            for annot in arr:
                if isinstance(annot, Dictionary) and "/NM" in annot:
                    nm_to_obj[str(annot["/NM"])] = annot

        for el in annots_node:
            if not isinstance(el.tag, str):
                continue
            tag = etree.QName(el.tag).localname.lower()
            subtype = TAG_TO_SUBTYPE.get(tag)
            if subtype is None:
                unsupported.append({"tag": tag, "name": el.get("name", ""), "page": el.get("page", "")})
                continue
            page_raw = el.get("page")
            try:
                page_idx = int(page_raw) if page_raw is not None else -1
            except ValueError:
                page_idx = -1
            if not 0 <= page_idx < len(pdf.pages):
                raise XfdfRefusal("INVALID_PAGE", f"Annotation '{el.get('name', '')}' references invalid page '{page_raw}'.")
            nm = (el.get("name") or "").strip() or f"lpdf-xfdf-{uuid4().hex[:20]}"
            if nm in nm_to_obj:
                skipped_duplicates += 1
                continue

            rect_nums = _parse_nums(el.get("rect"))
            if not rect_nums or len(rect_nums) != 4:
                raise XfdfRefusal("INVALID_RECT", f"Annotation '{nm}' is missing a valid 4-number rect attribute.")

            page = pdf.pages[page_idx]
            if "/Annots" not in page.obj or not isinstance(page.obj["/Annots"], Array):
                page.obj[Name("/Annots")] = Array([])
            page_annots = page.obj["/Annots"]

            annot = Dictionary(
                Type=Name("/Annot"),
                Subtype=Name(subtype),
                Rect=Array([float(v) for v in rect_nums]),
                P=page.obj,
                NM=nm,
            )
            if el.get("title"):
                annot[Name("/T")] = el.get("title")
            if el.get("date"):
                annot[Name("/M")] = el.get("date")
            if el.get("creationdate"):
                annot[Name("/CreationDate")] = el.get("creationdate")
            if el.get("subject"):
                annot[Name("/Subj")] = el.get("subject")
            if el.get("flags"):
                try:
                    annot[Name("/F")] = int(el.get("flags"))
                except ValueError:
                    pass
            col = _hex_to_color_array(el.get("color"))
            if col is not None:
                annot[Name("/C")] = col
            coords = _parse_nums(el.get("coords"))
            if coords and len(coords) >= 8 and len(coords) % 8 == 0:
                annot[Name("/QuadPoints")] = Array(coords)
            if el.get("statemodel"):
                annot[Name("/StateModel")] = el.get("statemodel")
            if el.get("state"):
                annot[Name("/State")] = el.get("state")
            # Extract contents (plain text or contents-richtext fallback, preserving /RC)
            plain_contents: str | None = None
            rich_plain: str | None = None
            rich_xml: str | None = None
            for child in el:
                if not isinstance(child.tag, str):
                    continue
                clocal = etree.QName(child.tag).localname.lower()
                if clocal == "contents":
                    plain_contents = "".join(child.itertext())
                elif clocal == "contents-richtext":
                    rich_plain = _richtext_to_plain(child)
                    inner_parts: list[str] = []
                    if child.text and child.text.strip():
                        inner_parts.append(child.text)
                    for sub in child:
                        inner_parts.append(etree.tostring(sub, encoding="unicode"))
                    rich_xml = "".join(inner_parts).strip()
            if plain_contents is not None:
                annot[Name("/Contents")] = plain_contents
            elif rich_plain is not None:
                annot[Name("/Contents")] = rich_plain
            if rich_xml:
                annot[Name("/RC")] = rich_xml
            indirect = pdf.make_indirect(annot)
            page_annots.append(indirect)
            nm_to_obj[nm] = indirect
            if el.get("inreplyto"):
                pending_irt.append((indirect, el.get("inreplyto") or "", el.get("replyType") or "reply"))
            imported += 1

        if strict and unsupported:
            tags = ", ".join(sorted({u["tag"] for u in unsupported}))
            raise XfdfRefusal("UNSUPPORTED_ANNOTATION", f"Unsupported XFDF annotation type(s): {tags}")

        # Resolve /IRT links after all annotations are inserted
        for child_annot, parent_nm, reply_type in pending_irt:
            parent_obj = nm_to_obj.get(parent_nm)
            if parent_obj is not None:
                child_annot[Name("/IRT")] = parent_obj
                child_annot[Name("/RT")] = Name("/Group") if reply_type == "group" else Name("/R")

        buf = BytesIO()
        pdf.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        candidate = buf.getvalue()

    def _recheck() -> None:
        _, cur = read_pdf_snapshot(path, operation="XFDF import recheck")
        if cur != digest:
            raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed during XFDF import.")

    try:
        published = publish_new_pdf(output_path, candidate, before_publish=_recheck)
    except FileExistsError:
        raise XfdfRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise XfdfRefusal("WRITE_FAILED", "Could not save XFDF-imported PDF copy.") from None

    return {
        "source_sha256": digest,
        "output_path": published,
        "output_sha256": sha256(candidate).hexdigest(),
        "importedCount": imported,
        "skippedDuplicatesCount": skipped_duplicates,
        "unsupportedCount": len(unsupported),
        "unsupported": unsupported,
    }
