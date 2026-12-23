"""Phase 5: Archival & standards compliance — inspector, preflight rules engine, PDF/A-1b/2b/3b, ICC, reports (Milestones 61-75)."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from html import escape as html_escape
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageCms

from ..pdfa_export import FORBIDDEN_ACTIONS, _srgb_icc_bytes, _xmp_packet, run_verapdf
from ..print_preflight import preflight_bytes
from .common import (
    ProductionRefusal,
    detect_signatures,
    open_pdf_bytes,
    publish_output_pdf,
    read_authorized_file_bytes,
    read_snapshot,
    refuse_if_signed,
    save_pdf_bytes,
)

VALIDATION_PROFILES: dict[str, dict[str, Any]] = {
    "pdfa-2b": {
        "label": "PDF/A-2b (ISO 19005-2)",
        "part": 2,
        "conformance": "B",
        "forbidTransparency": False,
        "forbidObjectStreams": False,
        "forbidEmbeddedFiles": False,
        "requireEmbeddedFonts": True,
        "requireOutputIntent": True,
        "forbidActions": True,
        "maxPdfVersion": "1.7",
    },
    "print-production": {
        "label": "Print Production Preflight",
        "part": None,
        "conformance": None,
        "forbidTransparency": False,
        "forbidObjectStreams": False,
        "forbidEmbeddedFiles": False,
        "requireEmbeddedFonts": True,
        "requireOutputIntent": False,
        "forbidActions": True,
        "maxPdfVersion": "2.0",
    },
    "archival-accounting": {
        "label": "Archival Accounting Workpaper",
        "part": 2,
        "conformance": "B",
        "forbidTransparency": False,
        "forbidObjectStreams": False,
        "forbidEmbeddedFiles": False,
        "requireEmbeddedFonts": True,
        "requireOutputIntent": True,
        "forbidActions": True,
        "maxPdfVersion": "1.7",
    },
}


def _detect_xmp_claims(pdf: pikepdf.Pdf) -> dict[str, Any]:
    meta = pdf.Root.get("/Metadata")
    if not isinstance(meta, Stream):
        return {"present": False, "pdfaPart": None, "pdfaConformance": None, "pdfuaPart": None, "title": None}
    try:
        raw = bytes(meta.read_bytes()).decode("utf-8", errors="ignore")
    except Exception:
        return {"present": True, "pdfaPart": None, "pdfaConformance": None, "pdfuaPart": None, "title": None}
    m_part = re.search(r"<pdfaid:part>(\d+)</pdfaid:part>", raw)
    m_conf = re.search(r"<pdfaid:conformance>([A-Za-z]+)</pdfaid:conformance>", raw)
    m_ua = re.search(r"<pdfuaid:part>(\d+)</pdfuaid:part>", raw)
    m_title = re.search(r"<dc:title>.*?<rdf:li[^>]*>(.*?)</rdf:li>", raw, re.S)
    return {
        "present": True,
        "pdfaPart": int(m_part.group(1)) if m_part else None,
        "pdfaConformance": m_conf.group(1).upper() if m_conf else None,
        "pdfuaPart": int(m_ua.group(1)) if m_ua else None,
        "title": m_title.group(1).strip() if m_title else None,
    }


def _inspect_icc_profiles(pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    oi = pdf.Root.get("/OutputIntents")
    if isinstance(oi, Array):
        for item in oi:
            if not isinstance(item, Dictionary):
                continue
            dest = item.get("/DestOutputProfile")
            if isinstance(dest, Stream):
                try:
                    raw = bytes(dest.read_bytes())
                    n_comp = int(dest.get("/N", 0))
                    profiles.append({
                        "source": "OutputIntent",
                        "subtype": str(item.get("/S", "")),
                        "identifier": str(item.get("/OutputConditionIdentifier", "")),
                        "components": n_comp,
                        "bytes": len(raw),
                        "sha256": sha256(raw).hexdigest()[:16],
                    })
                except Exception:
                    continue
    return profiles


def _has_transparency(pdf: pikepdf.Pdf) -> bool:
    for p in pdf.pages:
        if "/Group" in p.obj:
            return True
        res = p.obj.get("/Resources")
        if isinstance(res, Dictionary):
            egs = res.get("/ExtGState")
            if isinstance(egs, Dictionary):
                for _k, gs in egs.items():
                    if isinstance(gs, Dictionary):
                        ca = gs.get("/ca")
                        CA = gs.get("/CA")
                        if (ca is not None and float(ca) < 1.0) or (CA is not None and float(CA) < 1.0):
                            return True
                        bm = gs.get("/BM")
                        if bm is not None and str(bm) not in ("/Normal", "/Compatible"):
                            return True
    return False


def _has_prohibited_actions(pdf: pikepdf.Pdf) -> list[str]:
    hits: set[str] = set()
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [pdf.Root]
    while stack:
        node = stack.pop()
        try:
            og = node.objgen
        except Exception:
            og = (0, 0)
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        if isinstance(node, Dictionary):
            s = node.get("/S")
            if s in FORBIDDEN_ACTIONS:
                hits.add(str(s))
            if "/JS" in node or "/JavaScript" in node:
                hits.add("/JavaScript")
            for _k, v in node.items():
                if isinstance(v, (Dictionary, Array)):
                    stack.append(v)
        elif isinstance(node, Array):
            for v in node:
                if isinstance(v, (Dictionary, Array)):
                    stack.append(v)
    return sorted(hits)


def _count_embedded_files(pdf: pikepdf.Pdf) -> int:
    names = pdf.Root.get("/Names")
    if not isinstance(names, Dictionary):
        return 0
    ef = names.get("/EmbeddedFiles")
    if not isinstance(ef, Dictionary):
        return 0
    arr = ef.get("/Names")
    return len(arr) // 2 if isinstance(arr, Array) else 0


def inspect_standards(source_path: str | Path) -> dict[str, Any]:
    """Milestone 61 & 72: Inspect PDF version, XMP claims, OutputIntents, ICC, signatures, transparency, attachments."""
    data, digest = read_snapshot(source_path, operation="Inspect PDF standards")
    with open_pdf_bytes(data) as pdf:
        xmp = _detect_xmp_claims(pdf)
        info = pdf.trailer.get("/Info")
        info_title = str(info.get("/Title", "")).strip() if isinstance(info, Dictionary) and info.get("/Title") else None
        xmp_mismatch = bool(xmp["present"] and info_title and xmp["title"] and info_title != xmp["title"])
        icc = _inspect_icc_profiles(pdf)
        sig = detect_signatures(pdf)
        transp = _has_transparency(pdf)
        prohibited = _has_prohibited_actions(pdf)
        ef_count = _count_embedded_files(pdf)
        version = str(pdf.pdf_version)
        page_count = len(pdf.pages)
    return {
        "sourceSha256": digest,
        "pdfVersion": version,
        "pageCount": page_count,
        "xmp": xmp,
        "infoTitle": info_title,
        "infoXmpTitleMismatch": xmp_mismatch,
        "outputIntents": icc,
        "transparencyDetected": transp,
        "prohibitedActions": prohibited,
        "embeddedFileCount": ef_count,
        "signatures": sig,
    }


def _collect_unembedded_font_names(pf: dict[str, Any]) -> list[str]:
    """P12: Extract exact human-readable unembedded font names from preflight output."""
    names: list[str] = []
    seen: set[str] = set()
    for pg in (pf.get("pages") or []):
        for f in (pg.get("fonts") or []):
            if not isinstance(f, dict):
                continue
            if f.get("embedded") is False:
                bf = str(f.get("baseFont") or f.get("resource") or "UnknownFont").lstrip("/")
                if bf not in seen:
                    seen.add(bf)
                    names.append(bf)
    if not names:
        raw_unemb = pf.get("unembeddedFonts")
        if isinstance(raw_unemb, list):
            for x in raw_unemb:
                xs = str(x).lstrip("/")
                if xs not in seen:
                    seen.add(xs)
                    names.append(xs)
    return names


def _detect_unsupported_cmyk_colorspaces(pdf: pikepdf.Pdf) -> list[str]:
    """P6/X6: Deep scan EVERY PDF object (pages, Form XObjects, /AP stamps, shadings, resources) for CMYK and spot colors."""
    hits: set[str] = set()

    def _check_cs(cs: Any) -> None:
        if cs is None:
            return
        if cs == Name("/DeviceCMYK"):
            hits.add("DeviceCMYK")
        elif cs == Name("/Separation"):
            hits.add("Separation")
        elif cs == Name("/DeviceN"):
            hits.add("DeviceN")
        elif isinstance(cs, Array) and len(cs) > 0:
            head = cs[0]
            if head == Name("/DeviceCMYK"):
                hits.add("DeviceCMYK")
            elif head == Name("/Separation"):
                hits.add("Separation")
            elif head == Name("/DeviceN"):
                hits.add("DeviceN")
            elif head == Name("/ICCBased") and len(cs) > 1 and isinstance(cs[1], Stream):
                if int(cs[1].get("/N", 0) or 0) == 4:
                    hits.add("DeviceCMYK")

    seen_ogs: set[tuple[int, int]] = set()

    def _scan_obj(d: Any, depth: int = 0) -> None:
        if depth > 12 or d is None:
            return
        try:
            if isinstance(d, (Dictionary, Array, Stream)):
                og = d.objgen
                if og != (0, 0):
                    if og in seen_ogs:
                        return
                    seen_ogs.add(og)
            if isinstance(d, Array):
                if len(d) > 0 and d[0] in (Name("/DeviceCMYK"), Name("/Separation"), Name("/DeviceN"), Name("/ICCBased")):
                    _check_cs(d)
                for item in d:
                    if isinstance(item, (Dictionary, Array)):
                        _scan_obj(item, depth + 1)
            elif isinstance(d, (Dictionary, Stream)):
                for key in ("/ColorSpace", "/CS"):
                    if key in d:
                        val = d.get(key)
                        if isinstance(val, Dictionary):
                            for _, sub_cs in val.items():
                                _check_cs(sub_cs)
                        else:
                            _check_cs(val)
                for nested_k in ("/Resources", "/Shading", "/Pattern", "/XObject", "/AP", "/Group"):
                    if nested_k in d:
                        nv = d.get(nested_k)
                        if isinstance(nv, Dictionary):
                            _scan_obj(nv, depth + 1)
                            for _, sub_v in nv.items():
                                if isinstance(sub_v, (Dictionary, Array, Stream)):
                                    _scan_obj(sub_v, depth + 1)
                        elif isinstance(nv, (Array, Stream)):
                            _scan_obj(nv, depth + 1)
        except Exception:
            pass

    for obj in pdf.objects:
        try:
            if isinstance(obj, Array) and len(obj) > 0 and obj[0] in (Name("/DeviceCMYK"), Name("/Separation"), Name("/DeviceN"), Name("/ICCBased")):
                _check_cs(obj)
            elif isinstance(obj, Stream):
                _scan_obj(obj, 0)
                sub = obj.get("/Subtype")
                is_content_like = sub == Name("/Form") or obj.get("/PatternType") == 1
                if is_content_like or (sub is None and obj.get("/Type") is None and "/Length" in obj):
                    if int(obj.get("/Length", 0) or 0) <= 2_000_000:
                        try:
                            for operands, op in pikepdf.parse_content_stream(obj):
                                op_s = str(op)
                                if op_s in ("k", "K"):
                                    hits.add("DeviceCMYK")
                                elif op_s in ("cs", "CS") and operands and str(operands[0]) == "/DeviceCMYK":
                                    hits.add("DeviceCMYK")
                        except Exception:
                            pass
            elif isinstance(obj, Dictionary):
                _scan_obj(obj, 0)
        except Exception:
            continue
    return sorted(hits)


def run_preflight_profile(
    source_path: str | Path,
    *,
    profile: str = "pdfa-2b",
    custom_rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Milestones 62-67 & 74 / P6: Structured preflight rules engine (PDF/A-2b only; refuses 1b/3b by name)."""
    if profile in ("pdfa-1b", "pdfa-3b"):
        raise ProductionRefusal(
            "UNSUPPORTED_PDFA_PROFILE",
            f"PDF/A-{profile[-2:].lower()} is not supported; use PDF/A-2b (pdfa-2b) instead.",
        )
    if profile not in VALIDATION_PROFILES and not custom_rules:
        raise ProductionRefusal("INVALID_PROFILE", f"Unknown validation profile: {profile!r}")
    rules = dict(VALIDATION_PROFILES.get(profile, VALIDATION_PROFILES["pdfa-2b"]))
    if custom_rules:
        rules.update(custom_rules)

    data, digest = read_snapshot(source_path, operation="Preflight profile check")
    pf = preflight_bytes(data)
    std = inspect_standards(source_path)
    issues: list[dict[str, Any]] = []

    if rules.get("requireEmbeddedFonts"):
        unembedded = pf.get("unembeddedFonts", [])
        if isinstance(unembedded, list) and unembedded:
            issues.append({"code": "UNEMBEDDED_FONTS", "severity": "error", "message": f"{len(unembedded)} unembedded font(s): {unembedded[:8]}"})
        elif isinstance(unembedded, int) and unembedded > 0:
            issues.append({"code": "UNEMBEDDED_FONTS", "severity": "error", "message": f"{unembedded} unembedded font(s) detected."})

    if rules.get("forbidTransparency") and std["transparencyDetected"]:
        issues.append({"code": "TRANSPARENCY_FORBIDDEN", "severity": "error", "message": "Transparency or non-normal blending is forbidden in PDF/A-1b."})

    if rules.get("forbidEmbeddedFiles") and std["embeddedFileCount"] > 0:
        issues.append({"code": "EMBEDDED_FILES_FORBIDDEN", "severity": "error", "message": f"{std['embeddedFileCount']} embedded file(s) forbidden in PDF/A-1b."})

    if rules.get("forbidActions") and std["prohibitedActions"]:
        issues.append({"code": "PROHIBITED_CONTENT", "severity": "error", "message": f"Prohibited actions detected: {std['prohibitedActions']}"})

    if rules.get("requireOutputIntent") and not std["outputIntents"]:
        issues.append({"code": "MISSING_OUTPUT_INTENT", "severity": "warning", "message": "No OutputIntent ICC profile embedded yet."})

    if std["infoXmpTitleMismatch"]:
        issues.append({"code": "INFO_XMP_MISMATCH", "severity": "error", "message": "/Info /Title does not match XMP dc:title."})

    error_count = sum(1 for i in issues if i["severity"] == "error")
    return {
        "sourceSha256": digest,
        "profile": profile,
        "profileLabel": rules.get("label", profile),
        "pdfVersion": std["pdfVersion"],
        "passedStructuralRules": error_count == 0,
        "errorCount": error_count,
        "warningCount": sum(1 for i in issues if i["severity"] == "warning"),
        "issues": issues,
        "standards": std,
        "printPreflightSummary": pf.get("summary", {}),
    }


def convert_pdfa(
    source_path: str | Path,
    output_path: str | Path,
    *,
    profile: str = "pdfa-2b",
    title: str | None = None,
    author: str | None = None,
    embedded_files: list[dict[str, str]] | None = None,
    allow_strip_metadata_mismatch: bool = True,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestones 68-73 & 75 / P6 / P12: PDF/A-2b only; refuse 1b/3b by name, refuse DeviceCMYK, name unembedded fonts."""
    if profile in ("pdfa-1b", "pdfa-3b"):
        raise ProductionRefusal(
            "UNSUPPORTED_PDFA_PROFILE",
            f"PDF/A-{profile[-2:].lower()} is not supported; use PDF/A-2b (pdfa-2b) instead.",
        )
    if profile != "pdfa-2b":
        raise ProductionRefusal("INVALID_PDFA_PROFILE", f"Unsupported PDF/A profile: {profile!r}. Only pdfa-2b is supported.")
    part = 2
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Convert to PDF/A-2B")

    # Check signatures FIRST so signed PDFs always refuse with SIGNED_PDF!
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "PDF/A-2B conversion")

    # P12: Refuse unembedded fonts BEFORE publishing, naming each blocking font and offering remedy!
    pf = preflight_bytes(data, source_sha256=digest)
    unembedded_names = _collect_unembedded_font_names(pf)
    unembedded_cnt = pf.get("unembeddedFonts", 0)
    if unembedded_names or (isinstance(unembedded_cnt, int) and unembedded_cnt > 0) or (isinstance(unembedded_cnt, list) and len(unembedded_cnt) > 0):
        font_list = ", ".join(unembedded_names) if unembedded_names else str(unembedded_cnt)
        raise ProductionRefusal(
            "UNEMBEDDED_FONT",
            f"Cannot convert to PDF/A-2B: unembedded font(s) blocking conversion: {font_list}. Re-export the source with embedded fonts first.",
        )

    with open_pdf_bytes(data) as pdf:
        prohibited = _has_prohibited_actions(pdf)
        if prohibited:
            raise ProductionRefusal("PDFA_PROHIBITED_CONTENT", f"Cannot convert PDF containing prohibited actions: {prohibited}")
        bad_cs = _detect_unsupported_cmyk_colorspaces(pdf)
        if bad_cs:
            raise ProductionRefusal(
                "PDFA_UNSUPPORTED_COLORSPACE",
                f"Cannot convert to PDF/A-2B: color space(s) {', '.join(bad_cs)} are not covered by the embedded sRGB OutputIntent.",
            )

        src_info = pdf.trailer.get("/Info") if isinstance(pdf.trailer.get("/Info"), Dictionary) else Dictionary()
        eff_title = (title or (str(src_info.get("/Title", "")) if "/Title" in src_info else Path(source_path).stem)).strip() or Path(source_path).stem
        # A11: Preserve existing Author/Subject/Keywords/Creator instead of overwriting with 'LedgerPDF'!
        existing_author = str(src_info.get("/Author", "") or "").strip()
        if author and author != "LedgerPDF":
            eff_author = author.strip()
        elif existing_author:
            eff_author = existing_author
        else:
            eff_author = (author or "LedgerPDF").strip()
        eff_subject = str(src_info.get("/Subject", "") or "").strip()
        eff_keywords = str(src_info.get("/Keywords", "") or "").strip()
        eff_creator = str(src_info.get("/Creator", "") or "").strip()
        ts_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ts_pdf = datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")

        # Embed valid sRGB ICC OutputIntent
        icc_bytes = _srgb_icc_bytes()
        icc_stream = pdf.make_stream(icc_bytes)
        icc_stream[Name("/N")] = 3
        pdf.Root[Name("/OutputIntents")] = Array([Dictionary(
            Type=Name("/OutputIntent"),
            S=Name("/GTS_PDFA1"),
            OutputConditionIdentifier=pikepdf.String("sRGB IEC61966-2.1"),
            RegistryName=pikepdf.String("http://www.color.org"),
            DestOutputProfile=icc_stream,
        )])

        # Sync /Info and XMP metadata including preserved Subject, Keywords, Creator
        info = Dictionary(
            Title=pikepdf.String(eff_title),
            Author=pikepdf.String(eff_author),
            Producer=pikepdf.String("LedgerPDF Production Engine"),
            CreationDate=pikepdf.String(ts_pdf),
            ModDate=pikepdf.String(ts_pdf),
        )
        if eff_subject:
            info[Name("/Subject")] = pikepdf.String(eff_subject)
        if eff_keywords:
            info[Name("/Keywords")] = pikepdf.String(eff_keywords)
        if eff_creator:
            info[Name("/Creator")] = pikepdf.String(eff_creator)
        pdf.trailer[Name("/Info")] = pdf.make_indirect(info)
        xmp_bytes = _xmp_packet(
            eff_title,
            eff_author,
            "LedgerPDF Production Engine",
            ts_iso,
            part=part,
            conformance="B",
            creator=eff_creator,
            subject=eff_subject,
            keywords=eff_keywords,
        )
        xmp_stream = pdf.make_stream(xmp_bytes)
        xmp_stream[Name("/Type")] = Name("/Metadata")
        xmp_stream[Name("/Subtype")] = Name("/XML")
        pdf.Root[Name("/Metadata")] = xmp_stream

        # PDF/A-3b: attach associated files with /AFRelationship, refusing duplicates!
        if part == 3 and embedded_files:
            af_arr = Array()
            for item in embedded_files:
                fpath = Path(str(item["path"]))
                if fpath.name in pdf.attachments:
                    raise ProductionRefusal("ATTACHMENT_EXISTS", f"Attachment already exists in PDF/A-3b source: {fpath.name}")
                fbytes, _ = read_authorized_file_bytes(
                    fpath,
                    expected_sha256=item.get("expectedSha256"),
                    is_pdf=False,
                    operation="Read PDF/A-3b embedded file",
                )
                rel = str(item.get("relationship", "Source"))
                if rel not in ("Source", "Data", "Alternative", "Supplement", "Unspecified"):
                    rel = "Unspecified"
                mime = str(item.get("mimeType", "application/octet-stream"))
                ef_stream = pdf.make_stream(fbytes)
                ef_stream[Name("/Type")] = Name("/EmbeddedFile")
                ef_stream[Name("/Subtype")] = Name("/" + mime.replace("/", "#2F"))
                ef_stream[Name("/Params")] = Dictionary(Size=len(fbytes), ModDate=pikepdf.String(ts_pdf))
                fspec = pdf.make_indirect(Dictionary(
                    Type=Name("/Filespec"),
                    F=pikepdf.String(fpath.name),
                    UF=pikepdf.String(fpath.name),
                    AFRelationship=Name(f"/{rel}"),
                    EF=Dictionary(F=ef_stream),
                    Desc=pikepdf.String(str(item.get("description", fpath.name))),
                ))
                pdf.attachments[fpath.name] = fbytes
                af_arr.append(fspec)
            pdf.Root[Name("/AF")] = af_arr

        if part == 1:
            pdf.remove_unreferenced_resources()
            out_bytes = save_pdf_bytes(pdf, object_streams=False, compress_streams=True)
            buf = BytesIO()
            with pikepdf.open(BytesIO(out_bytes)) as p14:
                p14.save(buf, min_version="1.4", force_version="1.4", object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
            out_bytes = buf.getvalue()
        else:
            out_bytes = save_pdf_bytes(pdf, object_streams=True, compress_streams=True)

    # A11: Run structural validation BEFORE publishing output file!
    from ..pdfa_export import validate_pdfa_structural
    if part == 2:
        struct_val = validate_pdfa_structural(out_bytes)
        if not struct_val.get("passed", False):
            failed_rules = [c["rule"] for c in (struct_val.get("checks") or []) if not c.get("passed")]
            raise ProductionRefusal(
                "PDFA_VALIDATION_FAILED",
                f"Generated PDF/A-2b failed structural checks before publish: {', '.join(failed_rules)}",
            )

    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    post_check = run_preflight_profile(pub["outputPath"], profile=profile)
    try:
        ext_val = run_verapdf(str(pub["outputPath"]), flavour=f"{part}b")
    except Exception as exc:
        ext_val = {"status": "NOT_RUN", "flavour": f"{part}b", "passed": None, "detail": str(exc)}

    # A14: Correctly map run_verapdf return format (status='RAN' + passed=True)
    if ext_val.get("status") == "RAN":
        ind_compliant = bool(ext_val.get("passed") is True)
    elif ext_val.get("status") == "VERIFIED":
        ind_compliant = bool(ext_val.get("compliant", False))
    else:
        ind_compliant = False

    return {
        "profile": profile.upper().replace("PDFA-", "PDF/A-"),
        "attemptedConversion": True,
        "conversionSucceeded": True,
        "structuralChecksPassed": post_check["passedStructuralRules"],
        "independentValidator": ext_val,
        "independentlyValidatedCompliant": ind_compliant,
        "postPreflight": post_check,
        "sourceSha256": digest,
        **pub,
    }


def render_standards_report_html(report: dict[str, Any]) -> str:
    """Milestone 75: Generate human-readable HTML report paired with machine-readable JSON."""
    rows = "".join(
        f"<tr><td>{html_escape(str(i.get('severity','')))}</td><td>{html_escape(str(i.get('code','')))}</td><td>{html_escape(str(i.get('message','')))}</td></tr>"
        for i in (report.get("issues") or (report.get("postPreflight") or {}).get("issues") or [])
    )
    if not rows:
        rows = "<tr><td colspan='3'>No structural issues reported.</td></tr>"
    val = report.get("independentValidator") or {"status": "NOT_RUN"}
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>LedgerPDF Standards Report</title></head>"
        "<body><h1>LedgerPDF Standards &amp; Preflight Report</h1>"
        f"<p><strong>Profile:</strong> {html_escape(str(report.get('profile','')))} | "
        f"<strong>Independent Validator:</strong> {html_escape(str(val.get('status','NOT_RUN')))}</p>"
        f"<table border='1' cellpadding='6'><thead><tr><th>Severity</th><th>Code</th><th>Message</th></tr></thead><tbody>{rows}</tbody></table>"
        "</body></html>\n"
    )
