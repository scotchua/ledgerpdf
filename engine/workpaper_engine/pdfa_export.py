"""Export a separate PDF/A-2b (ISO 19005-2:2011) archival copy with validation reporting.

Design invariants:
- Never overwrites the original PDF; publishes exclusively via `publish_new_pdf`.
- Embeds a valid sRGB ICC profile in `/OutputIntents` (`/S /GTS_PDFA1`).
- Synchronizes `/Info` and XMP metadata with `pdfaid:part=2`, `pdfaid:conformance=B`.
- Never silently drops unsupported content (JS, Launch actions, signed docs,
  unembedded fonts, DeviceCMYK without CMYK OutputIntent, non-PDF/A embedded files);
  refuses with a structured `PDFA_*` error code and zero output instead.
- Runs independent `veraPDF --flavour 2b` when installed locally and retains its
  report bound to `output_sha256`; when absent, reports `NOT_RUN` honestly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any
from xml.sax.saxutils import escape

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageCms

from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot
from .print_preflight import preflight_bytes

PROFILE = "PDF/A-2b"
STANDARD = "ISO 19005-2:2011"
FORBIDDEN_ACTIONS = frozenset({
    Name("/JavaScript"), Name("/Launch"), Name("/Sound"),
    Name("/Movie"), Name("/ResetForm"), Name("/ImportData"),
    Name("/Rendition"), Name("/Trans"), Name("/GoTo3DView"),
})


class PdfARefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"PDFA_{code}: {message}")


def _srgb_icc_bytes() -> bytes:
    profile = ImageCms.createProfile("sRGB")
    return ImageCms.ImageCmsProfile(profile).tobytes()


def _xmp_packet(
    title: str,
    author: str,
    producer: str,
    timestamp_iso: str,
    part: int = 2,
    conformance: str = "B",
    *,
    creator: str = "",
    subject: str = "",
    keywords: str = "",
) -> bytes:
    t = escape(title)
    a = escape(author)
    p = escape(producer)
    ts = escape(timestamp_iso)
    optional_lines: list[str] = []
    if subject:
        optional_lines.append(
            f'      <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{escape(subject)}</rdf:li></rdf:Alt></dc:description>'
        )
    if creator:
        optional_lines.append(f"      <xmp:CreatorTool>{escape(creator)}</xmp:CreatorTool>")
    if keywords:
        optional_lines.append(f"      <pdf:Keywords>{escape(keywords)}</pdf:Keywords>")
    optional_block = ("\n" + "\n".join(optional_lines)) if optional_lines else ""
    xml = f'''<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/"
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
      <pdfaid:part>{part}</pdfaid:part>
      <pdfaid:conformance>{conformance}</pdfaid:conformance>
      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{t}</rdf:li></rdf:Alt></dc:title>
      <dc:creator><rdf:Seq><rdf:li>{a}</rdf:li></rdf:Seq></dc:creator>
      <xmp:CreateDate>{ts}</xmp:CreateDate>
      <xmp:ModifyDate>{ts}</xmp:ModifyDate>
      <xmp:MetadataDate>{ts}</xmp:MetadataDate>
      <pdf:Producer>{p}</pdf:Producer>{optional_block}
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
    return xml.encode("utf-8")


def _pdf_date(dt: datetime) -> str:
    return dt.strftime("D:%Y%m%d%H%M%SZ")


def _has_forbidden_actions(pdf: pikepdf.Pdf) -> str | None:
    root = pdf.Root
    if "/OpenAction" in root and isinstance(root["/OpenAction"], Dictionary):
        s = root["/OpenAction"].get("/S")
        if s in FORBIDDEN_ACTIONS:
            return f"OpenAction uses forbidden action {s}."
    names = root.get("/Names")
    if isinstance(names, Dictionary):
        if "/JavaScript" in names:
            return "Document contains JavaScript name tree."
        if "/EmbeddedFiles" in names:
            ef = names["/EmbeddedFiles"]
            if isinstance(ef, Dictionary) and ef.get("/Names"):
                return "Document contains embedded files without verified PDF/A-2 AFRelationship."
    for obj in pdf.objects:
        if isinstance(obj, Dictionary):
            if obj.get("/S") in FORBIDDEN_ACTIONS:
                return f"Object uses forbidden action {obj.get('/S')}."
            if "/JS" in obj:
                return "Document contains JavaScript (/JS) payload."
            if obj.get("/Subtype") == Name("/RichMedia") or obj.get("/Subtype") == Name("/3D"):
                return f"Unsupported multimedia annotation subtype {obj.get('/Subtype')}."
    return None


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False
    for f in fields:
        if isinstance(f, Dictionary) and f.get("/FT") == Name("/Sig") and "/V" in f:
            return True
    return False


ALLOWED_PDFA_INFO_KEYS = frozenset({
    "/Title", "/Author", "/Subject", "/Keywords", "/Creator", "/Producer", "/CreationDate", "/ModDate",
})
FORBIDDEN_ANNOT_FLAGS = 1 | 2 | 32 | 256  # Invisible (1), Hidden (2), NoView (32), ToggleNoView (256)


def _requires_appearance_stream(annot: Dictionary) -> bool:
    """ISO 19005-2 §6.3.3: Popup, Link, and zero-size Rect annotations are exempt from /AP."""
    if annot.get("/Subtype") in (Name("/Popup"), Name("/Link")):
        return False
    rect = annot.get("/Rect")
    if isinstance(rect, Array) and len(rect) == 4:
        try:
            w = abs(float(rect[2]) - float(rect[0]))
            h = abs(float(rect[3]) - float(rect[1]))
            if w == 0.0 or h == 0.0:
                return False
        except (TypeError, ValueError):
            pass
    return True


def _has_normal_appearance(annot: Dictionary) -> bool:
    ap = annot.get("/AP")
    return isinstance(ap, Dictionary) and "/N" in ap


def _sanitize_annotations_for_pdfa(pdf: pikepdf.Pdf) -> None:
    for p_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if not isinstance(annot, Dictionary):
                continue
            subtype = annot.get("/Subtype")
            if subtype == Name("/Popup"):
                continue
            if _requires_appearance_stream(annot) and not _has_normal_appearance(annot):
                raise PdfARefusal(
                    "MISSING_ANNOTATION_AP",
                    f"Visible {subtype} annotation on page {p_idx + 1} lacks required /AP appearance stream.",
                )
            flags = (int(annot.get("/F", 0) or 0) & ~FORBIDDEN_ANNOT_FLAGS) | 4  # Print flag (ISO 19005-2 §6.3.2)
            annot[Name("/F")] = flags


def _find_verapdf() -> str | None:
    override = os.environ.get("VERAPDF_BIN")
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    return shutil.which("verapdf")


def validate_pdfa_structural(data: bytes) -> dict[str, Any]:
    """Deterministic ISO 19005-2 (PDF/A-2b) structural checks (NOT a substitute for veraPDF)."""
    checks: list[dict[str, Any]] = []
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        checks.append({
            "rule": "encrypted",
            "passed": not pdf.is_encrypted,
            "detail": "Document must not be encrypted.",
        })
        # OutputIntent with ICC profile
        oi = pdf.Root.get("/OutputIntents")
        has_valid_oi = False
        if isinstance(oi, Array):
            for entry in oi:
                if (isinstance(entry, Dictionary)
                        and entry.get("/S") == Name("/GTS_PDFA1")
                        and isinstance(entry.get("/DestOutputProfile"), Stream)):
                    raw_icc = bytes(entry["/DestOutputProfile"].read_bytes())
                    has_valid_oi = len(raw_icc) >= 128 and raw_icc[36:40] == b"acsp"
        checks.append({
            "rule": "output_intent_icc",
            "passed": has_valid_oi,
            "detail": "PDF/A-2b requires a GTS_PDFA1 OutputIntent with a valid ICC profile.",
        })
        # XMP Metadata with pdfaid:part=2 and pdfaid:conformance=B
        meta = pdf.Root.get("/Metadata")
        xmp_text = bytes(meta.read_bytes()).decode("utf-8", errors="replace") if isinstance(meta, Stream) else ""
        xmp_ok = (
            "<pdfaid:part>2</pdfaid:part>" in xmp_text
            and "<pdfaid:conformance>B</pdfaid:conformance>" in xmp_text
        )
        checks.append({
            "rule": "xmp_pdfaid_2b",
            "passed": xmp_ok,
            "detail": "XMP metadata must declare pdfaid:part=2 and pdfaid:conformance=B.",
        })
        # Info / XMP synchronization (ISO 19005-2 §6.6.2.3)
        info_issues: list[str] = []
        for k, v in pdf.docinfo.items():
            ks = str(k)
            if ks not in ALLOWED_PDFA_INFO_KEYS:
                info_issues.append(f"Unsynchronized /Info key {ks}")
                continue
            val = escape(str(v))
            if ks == "/Creator" and f"<xmp:CreatorTool>{val}</xmp:CreatorTool>" not in xmp_text:
                info_issues.append("/Creator missing matching xmp:CreatorTool")
            elif ks == "/Subject" and f"<dc:description><rdf:Alt><rdf:li xml:lang=\"x-default\">{val}</rdf:li></rdf:Alt></dc:description>" not in xmp_text:
                info_issues.append("/Subject missing matching dc:description")
            elif ks == "/Keywords" and f"<pdf:Keywords>{val}</pdf:Keywords>" not in xmp_text:
                info_issues.append("/Keywords missing matching pdf:Keywords")
            elif ks == "/Producer" and f"<pdf:Producer>{val}</pdf:Producer>" not in xmp_text:
                info_issues.append("/Producer missing matching pdf:Producer")
            elif ks == "/Title" and f"<dc:title><rdf:Alt><rdf:li xml:lang=\"x-default\">{val}</rdf:li></rdf:Alt></dc:title>" not in xmp_text:
                info_issues.append("/Title missing matching dc:title")
            elif ks == "/Author" and f"<dc:creator><rdf:Seq><rdf:li>{val}</rdf:li></rdf:Seq></dc:creator>" not in xmp_text:
                info_issues.append("/Author missing matching dc:creator")
        checks.append({
            "rule": "info_xmp_sync",
            "passed": len(info_issues) == 0,
            "detail": "; ".join(info_issues) if info_issues else "All /Info keys are synchronized with XMP.",
        })
        # Annotation flags & appearances (ISO 19005-2 §6.3.1, §6.3.3)
        flag_issues: list[str] = []
        ap_issues: list[str] = []
        for p_idx, page in enumerate(pdf.pages):
            annots = page.obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            for a_idx, annot in enumerate(annots):
                if not isinstance(annot, Dictionary):
                    continue
                subtype = annot.get("/Subtype")
                if subtype == Name("/Popup"):
                    continue
                if "/F" not in annot:
                    flag_issues.append(f"p{p_idx + 1}:annot{a_idx} missing /F key")
                else:
                    flags = int(annot.get("/F", 0) or 0)
                    if flags & FORBIDDEN_ANNOT_FLAGS:
                        flag_issues.append(f"p{p_idx + 1}:annot{a_idx} has forbidden flags ({flags & FORBIDDEN_ANNOT_FLAGS})")
                    if (flags & 4) == 0:
                        flag_issues.append(f"p{p_idx + 1}:annot{a_idx} missing Print flag (4)")
                if _requires_appearance_stream(annot) and not _has_normal_appearance(annot):
                    ap_issues.append(f"p{p_idx + 1}:annot{a_idx} ({subtype}) missing /AP /N")
        checks.append({
            "rule": "annotation_flags",
            "passed": len(flag_issues) == 0,
            "detail": "; ".join(flag_issues) if flag_issues else "All non-Popup annotations have PDF/A-compliant flags.",
        })
        checks.append({
            "rule": "annotation_appearances",
            "passed": len(ap_issues) == 0,
            "detail": "; ".join(ap_issues) if ap_issues else "All visible annotations have /AP appearance streams.",
        })
        # Forbidden actions
        forbidden = _has_forbidden_actions(pdf)
        checks.append({
            "rule": "no_forbidden_actions",
            "passed": forbidden is None,
            "detail": forbidden or "No forbidden actions, JavaScript, or unverified embedded files found.",
        })
        # File ID present
        checks.append({
            "rule": "trailer_id",
            "passed": "/ID" in pdf.trailer,
            "detail": "Trailer /ID array must be present.",
        })
    pf = preflight_bytes(data)
    checks.append({
        "rule": "all_fonts_embedded",
        "passed": pf["unembeddedFonts"] == 0,
        "detail": f"{pf['unembeddedFonts']} unembedded font(s) found.",
    })
    passed = all(c["passed"] for c in checks)
    return {
        "validator": "structural_iso19005_2_subset",
        "profile": PROFILE,
        "passed": passed,
        "checks": checks,
    }


def run_verapdf(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
    exe = _find_verapdf()
    if not exe:
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "NOT_RUN",
            "reason": "veraPDF binary and/or Java runtime are not installed on this host.",
            "passed": None,
        }
    try:
        proc = subprocess.run(
            [exe, "--flavour", flavour, "--format", "json", pdf_path],
            capture_output=True,
            text=True,
            timeout=120,
        )
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "RAN",
            "exitCode": proc.returncode,
            "passed": proc.returncode == 0,
            "reportRaw": proc.stdout[:100_000],
            "stderr": proc.stderr[:4_000],
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "ERROR",
            "reason": str(exc),
            "passed": None,
        }


def export_pdfa_copy(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    output_path = command.get("output_path")
    expected_sha = command.get("expected_sha256")
    if not isinstance(path, str) or not path:
        raise PdfARefusal("INVALID_PATH", "Provide a source PDF path.")
    if not isinstance(output_path, str) or not output_path:
        raise PdfARefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise PdfARefusal("OVERWRITE_REFUSED", "PDF/A export must write to a separate copy.")

    try:
        data, source_digest = read_pdf_snapshot(path, operation="PDF/A-2b export")
    except (OSError, ValueError):
        raise PdfARefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    if expected_sha is not None and expected_sha != source_digest:
        raise PdfARefusal("SOURCE_CHANGED", "Source PDF changed. Reload before exporting PDF/A.")

    pf = preflight_bytes(data, source_sha256=source_digest)
    if pf["unembeddedFonts"] > 0:
        raise PdfARefusal(
            "UNEMBEDDED_FONT",
            f"Cannot export PDF/A-2b: {pf['unembeddedFonts']} font(s) are not embedded. Embed fonts first instead of dropping text.",
        )

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise PdfARefusal("ENCRYPTED_PDF", "Encrypted PDFs cannot be converted to PDF/A-2b.")
        if _is_signed(pdf):
            raise PdfARefusal("SIGNED_PDF", "Signed PDFs cannot be rewritten to PDF/A-2b without invalidating signatures.")
        forbidden = _has_forbidden_actions(pdf)
        if forbidden:
            raise PdfARefusal("UNSUPPORTED_CONTENT", f"Refusing silent content loss: {forbidden}")
        if "DeviceCMYK" in pf["colorSpaces"] and not pf["outputIntents"]:
            raise PdfARefusal(
                "CMYK_WITHOUT_INTENT",
                "DeviceCMYK content requires an explicit CMYK OutputIntent; refusing silent color shift.",
            )

        now = datetime.now(timezone.utc).replace(microsecond=0)
        ts_iso = now.isoformat().replace("+00:00", "Z")
        pdf_date = _pdf_date(now)

        info = pdf.docinfo
        title = str(info.get("/Title", "") or Path(path).stem)
        author = str(info.get("/Author", "") or "LedgerPDF")
        creator = str(info.get("/Creator", "") or "").strip()
        subject = str(info.get("/Subject", "") or "").strip()
        keywords = str(info.get("/Keywords", "") or "").strip()
        producer = "LedgerPDF PDF/A-2b Exporter"

        for k in list(info.keys()):
            if str(k) not in ALLOWED_PDFA_INFO_KEYS:
                del info[k]

        info[Name("/Title")] = title
        info[Name("/Author")] = author
        info[Name("/Producer")] = producer
        info[Name("/CreationDate")] = pdf_date
        info[Name("/ModDate")] = pdf_date
        for key_name, val in (("/Creator", creator), ("/Subject", subject), ("/Keywords", keywords)):
            if val:
                info[Name(key_name)] = val
            elif Name(key_name) in info:
                del info[Name(key_name)]

        # Embed valid sRGB ICC OutputIntent if none already present
        if not pdf.Root.get("/OutputIntents"):
            icc_bytes = _srgb_icc_bytes()
            icc_stream = Stream(pdf, icc_bytes)
            icc_stream[Name("/N")] = 3
            icc_stream[Name("/Alternate")] = Name("/DeviceRGB")
            intent = Dictionary(
                Type=Name("/OutputIntent"),
                S=Name("/GTS_PDFA1"),
                OutputConditionIdentifier="sRGB IEC61966-2.1",
                RegistryName="http://www.color.org",
                Info="sRGB IEC61966-2.1",
                DestOutputProfile=pdf.make_indirect(icc_stream),
            )
            pdf.Root[Name("/OutputIntents")] = Array([pdf.make_indirect(intent)])

        xmp_bytes = _xmp_packet(
            title,
            author,
            producer,
            ts_iso,
            part=2,
            conformance="B",
            creator=creator,
            subject=subject,
            keywords=keywords,
        )
        meta_stream = Stream(pdf, xmp_bytes)
        meta_stream[Name("/Type")] = Name("/Metadata")
        meta_stream[Name("/Subtype")] = Name("/XML")
        pdf.Root[Name("/Metadata")] = pdf.make_indirect(meta_stream)

        _sanitize_annotations_for_pdfa(pdf)

        buf = BytesIO()
        pdf.save(
            buf,
            min_version="1.7",
            object_stream_mode=pikepdf.ObjectStreamMode.disable,
            deterministic_id=True,
        )
        candidate = buf.getvalue()

    structural = validate_pdfa_structural(candidate)
    if not structural["passed"]:
        failed = [c["rule"] for c in structural["checks"] if not c["passed"]]
        raise PdfARefusal("VALIDATION_FAILED", f"Generated PDF/A-2b failed structural checks: {', '.join(failed)}")

    try:
        published_path = publish_new_pdf(
            output_path,
            candidate,
            before_publish=lambda: read_pdf_snapshot(path, operation="PDF/A-2b export verify")
            if expected_sha is None
            else _assert_same(path, source_digest),
        )
    except FileExistsError:
        raise PdfARefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise PdfARefusal("WRITE_FAILED", "Could not write PDF/A-2b copy.") from None

    output_sha = sha256(candidate).hexdigest()
    verapdf_report = run_verapdf(published_path, flavour="2b")
    return {
        "profile": PROFILE,
        "standard": STANDARD,
        "source_sha256": source_digest,
        "output_path": published_path,
        "output_sha256": output_sha,
        "bytes": len(candidate),
        "structuralValidation": structural,
        "independentValidator": verapdf_report,
    }


def _assert_same(path: str, expected_sha: str) -> None:
    _, current = read_pdf_snapshot(path, operation="PDF/A-2b export recheck")
    if current != expected_sha:
        raise PdfARefusal("SOURCE_CHANGED", "Source PDF changed during PDF/A-2b export.")
