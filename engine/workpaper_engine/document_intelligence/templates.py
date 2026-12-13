"""Milestone 11: Reusable Accounting Extraction Templates & Layout-Drift Guard.

Supports versioned JSON templates with visual regions, named fields, anchor
labels + relative positioning, repeating table zones, field validators,
conditional rules, auto/manual selection, extraction history, human correction
overrides, consolidated multi-document Excel batch export, and STRICT
layout-drift detection that refuses unsafe automatic extraction when document
geometry drifts beyond tolerance.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill

from . import DocumentIntelligenceError
from .analyzer import AnalysisOptions, analyze_pdf
from .export_excel import sanitize_excel_text
from .financial import parse_date_string, parse_financial_amount
from .ir import BBox, DocumentModel, PageModel, SourceRef
from .tables import extract_tables


@dataclass(frozen=True)
class TemplateAnchor:
    anchor_id: str
    expected_text: str
    expected_box: BBox
    max_drift: float = 0.08  # normalized page units
    page_index: int = 0
    required: bool = True


@dataclass(frozen=True)
class TemplateFieldSpec:
    field_name: str
    data_type: str = "text"  # "text" | "currency" | "number" | "date"
    page_index: int = 0
    region: BBox | None = None
    anchor_id: str | None = None
    relative_offset: tuple[float, float, float, float] | None = None  # dx0, dy0, dx1, dy1 from anchor.box
    required: bool = False
    regex_validator: str | None = None
    min_amount: str | None = None  # Decimal string
    max_amount: str | None = None
    conditional_when_field: str | None = None
    conditional_equals: str | None = None


@dataclass(frozen=True)
class TemplateTableRegion:
    region_name: str
    page_index: int
    box: BBox


@dataclass
class ExtractionTemplate:
    template_id: str
    name: str
    version: str
    document_type: str
    match_keywords: list[str]
    anchors: list[TemplateAnchor]
    fields: list[TemplateFieldSpec]
    table_regions: list[TemplateTableRegion] = field(default_factory=list)
    expected_aspect_ratio: float | None = None  # width/height

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": "1.0.0",
            "templateId": self.template_id,
            "name": self.name,
            "version": self.version,
            "documentType": self.document_type,
            "matchKeywords": self.match_keywords,
            "expectedAspectRatio": self.expected_aspect_ratio,
            "anchors": [
                {
                    "anchorId": a.anchor_id,
                    "expectedText": a.expected_text,
                    "expectedBox": a.expected_box.to_list(),
                    "maxDrift": a.max_drift,
                    "pageIndex": a.page_index,
                    "required": a.required,
                }
                for a in self.anchors
            ],
            "fields": [
                {
                    "fieldName": f.field_name,
                    "dataType": f.data_type,
                    "pageIndex": f.page_index,
                    "region": f.region.to_list() if f.region else None,
                    "anchorId": f.anchor_id,
                    "relativeOffset": list(f.relative_offset) if f.relative_offset else None,
                    "required": f.required,
                    "regexValidator": f.regex_validator,
                    "minAmount": f.min_amount,
                    "maxAmount": f.max_amount,
                    "conditionalWhenField": f.conditional_when_field,
                    "conditionalEquals": f.conditional_equals,
                }
                for f in self.fields
            ],
            "tableRegions": [
                {"regionName": tr.region_name, "pageIndex": tr.page_index, "box": tr.box.to_list()}
                for tr in self.table_regions
            ],
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_json_dict(), indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "ExtractionTemplate":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            template_id=d["templateId"],
            name=d["name"],
            version=d["version"],
            document_type=d["documentType"],
            match_keywords=list(d.get("matchKeywords", [])),
            expected_aspect_ratio=d.get("expectedAspectRatio"),
            anchors=[
                TemplateAnchor(
                    anchor_id=a["anchorId"],
                    expected_text=a["expectedText"],
                    expected_box=BBox.from_list(a["expectedBox"]),
                    max_drift=float(a.get("maxDrift", 0.08)),
                    page_index=int(a.get("pageIndex", 0)),
                    required=bool(a.get("required", True)),
                )
                for a in d.get("anchors", [])
            ],
            fields=[
                TemplateFieldSpec(
                    field_name=f["fieldName"],
                    data_type=f.get("dataType", "text"),
                    page_index=int(f.get("pageIndex", 0)),
                    region=BBox.from_list(f["region"]) if f.get("region") else None,
                    anchor_id=f.get("anchorId"),
                    relative_offset=tuple(f["relativeOffset"]) if f.get("relativeOffset") else None,
                    required=bool(f.get("required", False)),
                    regex_validator=f.get("regexValidator"),
                    min_amount=f.get("minAmount"),
                    max_amount=f.get("maxAmount"),
                    conditional_when_field=f.get("conditionalWhenField"),
                    conditional_equals=f.get("conditionalEquals"),
                )
                for f in d.get("fields", [])
            ],
            table_regions=[
                TemplateTableRegion(
                    region_name=tr["regionName"],
                    page_index=int(tr.get("pageIndex", 0)),
                    box=BBox.from_list(tr["box"]),
                )
                for tr in d.get("tableRegions", [])
            ],
        )


@dataclass
class ExtractedTemplateField:
    field_name: str
    raw_value: str
    parsed_value: str | None
    data_type: str
    valid: bool
    validation_errors: list[str]
    source_ref: SourceRef | None = None
    human_corrected: bool = False


@dataclass
class TemplateExtractionResult:
    template_id: str
    template_version: str
    file_path: str
    file_sha256: str
    status: str  # "extracted" | "drift_detected" | "validation_failed"
    refused: bool
    drift_details: list[str]
    fields: dict[str, ExtractedTemplateField]
    tables: dict[str, list[list[str]]]
    timestamp_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "templateId": self.template_id,
            "templateVersion": self.template_version,
            "filePath": self.file_path,
            "fileSha256": self.file_sha256,
            "status": self.status,
            "refused": self.refused,
            "driftDetails": self.drift_details,
            "timestampUtc": self.timestamp_utc,
            "fields": {
                k: {
                    "fieldName": v.field_name,
                    "rawValue": v.raw_value,
                    "parsedValue": v.parsed_value,
                    "dataType": v.data_type,
                    "valid": v.valid,
                    "validationErrors": v.validation_errors,
                    "humanCorrected": v.human_corrected,
                    "sourceRef": v.source_ref.to_dict() if v.source_ref else None,
                }
                for k, v in self.fields.items()
            },
            "tables": self.tables,
        }


def _find_anchor_box(page: PageModel, expected_text: str) -> BBox | None:
    target = expected_text.strip().lower()
    # Check full lines first, then individual words
    for ln in page.lines:
        if target in ln.text.lower():
            # Compute tight box around matching tokens
            toks = target.split()
            if len(toks) == 1:
                for w in ln.words:
                    if target in w.text.lower():
                        return w.box
            return ln.box
    return None


def match_template(
    doc_model: DocumentModel,
    templates: list[ExtractionTemplate],
) -> tuple[ExtractionTemplate | None, float]:
    """Auto-select the highest-scoring template based on keyword and anchor matches."""
    full_text = "\n".join(ln.text for p in doc_model.pages for ln in p.lines).lower()
    best: tuple[float, ExtractionTemplate | None] = (0.0, None)
    for tpl in templates:
        kw_hits = sum(1 for kw in tpl.match_keywords if kw.lower() in full_text)
        kw_score = kw_hits / max(1, len(tpl.match_keywords))
        anc_hits = 0
        for a in tpl.anchors:
            if a.page_index < len(doc_model.pages) and _find_anchor_box(doc_model.pages[a.page_index], a.expected_text):
                anc_hits += 1
        anc_score = anc_hits / max(1, len(tpl.anchors))
        score = 0.45 * kw_score + 0.55 * anc_score
        if score > best[0]:
            best = (score, tpl)
    if best[0] < 0.5:
        return None, round(best[0], 4)
    return best[1], round(best[0], 4)


def apply_template(
    pdf_path: str | Path,
    template: ExtractionTemplate,
    *,
    doc_model: DocumentModel | None = None,
    corrections: dict[str, str] | None = None,
) -> TemplateExtractionResult:
    """Apply an accounting extraction template with strict layout-drift refusal."""
    path = Path(pdf_path)
    model = doc_model or analyze_pdf(str(path), options=AnalysisOptions(detect_handwriting=False))
    now_iso = datetime.now(timezone.utc).isoformat()

    drift_details: list[str] = []
    anchor_actual: dict[str, BBox] = {}

    if template.expected_aspect_ratio is not None and model.pages:
        p0 = model.pages[0]
        actual_ar = p0.width_pt / max(1.0, p0.height_pt)
        if abs(actual_ar - template.expected_aspect_ratio) > 0.12:
            drift_details.append(
                f"Page aspect ratio drifted: expected {template.expected_aspect_ratio:.2f}, observed {actual_ar:.2f}."
            )

    for anc in template.anchors:
        if anc.page_index >= len(model.pages):
            if anc.required:
                drift_details.append(f"Required anchor '{anc.anchor_id}' page {anc.page_index} does not exist.")
            continue
        found = _find_anchor_box(model.pages[anc.page_index], anc.expected_text)
        if found is None:
            if anc.required:
                drift_details.append(f"Required anchor '{anc.anchor_id}' ('{anc.expected_text}') not found on page {anc.page_index + 1}.")
            continue
        dist = math.hypot(found.x0 - anc.expected_box.x0, found.y0 - anc.expected_box.y0)
        if dist > anc.max_drift:
            drift_details.append(
                f"Anchor '{anc.anchor_id}' drifted by {dist:.3f} (limit {anc.max_drift:.3f}) from expected position."
            )
        anchor_actual[anc.anchor_id] = found

    if drift_details:
        # STRICT SAFETY: Refuse unsafe automatic extraction when layout drifted!
        return TemplateExtractionResult(
            template_id=template.template_id,
            template_version=template.version,
            file_path=str(path),
            file_sha256=model.file_sha256,
            status="drift_detected",
            refused=True,
            drift_details=drift_details,
            fields={},
            tables={},
            timestamp_utc=now_iso,
        )

    extracted_fields: dict[str, ExtractedTemplateField] = {}
    any_invalid = False
    corr = corrections or {}

    for spec in template.fields:
        # Conditional rule check
        if spec.conditional_when_field:
            prev = extracted_fields.get(spec.conditional_when_field)
            if not prev or (prev.parsed_value or prev.raw_value).strip().lower() != (spec.conditional_equals or "").strip().lower():
                continue

        if spec.page_index >= len(model.pages):
            continue
        page = model.pages[spec.page_index]

        target_box = spec.region
        if spec.anchor_id and spec.anchor_id in anchor_actual and spec.relative_offset:
            ab = anchor_actual[spec.anchor_id]
            dx0, dy0, dx1, dy1 = spec.relative_offset
            target_box = BBox(
                max(0.0, ab.x0 + dx0),
                max(0.0, ab.y0 + dy0),
                min(1.0, ab.x1 + dx1),
                min(1.0, ab.y1 + dy1),
            )

        words = [
            w for w in page.words
            if target_box is not None
            and target_box.x0 - 0.004 <= w.box.cx <= target_box.x1 + 0.004
            and target_box.y0 - 0.004 <= w.box.cy <= target_box.y1 + 0.004
        ]
        words.sort(key=lambda w: (round(w.box.cy, 3), w.box.x0))
        raw_val = " ".join(w.text for w in words).strip()
        human_corr = False
        if spec.field_name in corr:
            raw_val = corr[spec.field_name]
            human_corr = True

        src_ref = None
        if words:
            tb = words[0].box
            for w in words[1:]:
                tb = tb.union(w.box)
            src_ref = SourceRef(
                file_sha256=model.file_sha256,
                page_index=page.page_index,
                page_number=page.page_number,
                box=tb,
                provenance="inferred" if human_corr else words[0].provenance,
                confidence=1.0 if human_corr else sum(w.confidence for w in words) / len(words),
                engine="template",
            )

        val_errors: list[str] = []
        parsed_val: str | None = raw_val or None
        if spec.required and not raw_val:
            val_errors.append(f"Required field '{spec.field_name}' is empty.")
        if raw_val and spec.regex_validator and not re.search(spec.regex_validator, raw_val):
            val_errors.append(f"Value '{raw_val}' failed regex validator '{spec.regex_validator}'.")
        if raw_val and spec.data_type in ("currency", "number"):
            pa = parse_financial_amount(raw_val)
            if pa.amount is None:
                val_errors.append(f"Could not parse '{raw_val}' as {spec.data_type}.")
            else:
                parsed_val = str(pa.amount)
                if spec.min_amount is not None and pa.amount < Decimal(spec.min_amount):
                    val_errors.append(f"Amount {pa.amount} below minimum {spec.min_amount}.")
                if spec.max_amount is not None and pa.amount > Decimal(spec.max_amount):
                    val_errors.append(f"Amount {pa.amount} above maximum {spec.max_amount}.")
        elif raw_val and spec.data_type == "date":
            iso = parse_date_string(raw_val)
            if not iso:
                val_errors.append(f"Invalid date '{raw_val}'.")
            else:
                parsed_val = iso

        if val_errors:
            any_invalid = True

        extracted_fields[spec.field_name] = ExtractedTemplateField(
            field_name=spec.field_name,
            raw_value=raw_val,
            parsed_value=parsed_val,
            data_type=spec.data_type,
            valid=not val_errors,
            validation_errors=val_errors,
            source_ref=src_ref,
            human_corrected=human_corr,
        )

    extracted_tables: dict[str, list[list[str]]] = {}
    for tr in template.table_regions:
        tres = extract_tables(path, doc_model=model, pages=[tr.page_index], region=tr.box)
        if tres.tables:
            extracted_tables[tr.region_name] = tres.tables[0].to_matrix()

    return TemplateExtractionResult(
        template_id=template.template_id,
        template_version=template.version,
        file_path=str(path),
        file_sha256=model.file_sha256,
        status="validation_failed" if any_invalid else "extracted",
        refused=False,
        drift_details=[],
        fields=extracted_fields,
        tables=extracted_tables,
        timestamp_utc=now_iso,
    )


def export_template_batch_to_excel(
    results: list[TemplateExtractionResult],
    output_xlsx: str | Path,
) -> Path:
    """Export consolidated multi-document template extraction results to Excel."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Consolidated_Extract"

    all_field_names: list[str] = []
    for r in results:
        for fn in r.fields.keys():
            if fn not in all_field_names:
                all_field_names.append(fn)

    headers = ["File", "SHA-256", "Template", "Status", "Refused"] + all_field_names
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=ci, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1E293B")

    for ri, res in enumerate(results, start=2):
        ws.cell(row=ri, column=1, value=Path(res.file_path).name)
        ws.cell(row=ri, column=2, value=res.file_sha256[:16])
        ws.cell(row=ri, column=3, value=f"{res.template_id}@{res.template_version}")
        ws.cell(row=ri, column=4, value=res.status)
        ws.cell(row=ri, column=5, value="YES" if res.refused else "NO")
        for fi, fn in enumerate(all_field_names, start=6):
            ef = res.fields.get(fn)
            if ef is None:
                continue
            val = ef.parsed_value if ef.parsed_value is not None else ef.raw_value
            if ef.data_type in ("currency", "number") and ef.parsed_value:
                try:
                    ws.cell(row=ri, column=fi, value=float(Decimal(ef.parsed_value))).number_format = "#,##0.00;(#,##0.00);\"-\""
                    continue
                except Exception:
                    pass
            ws.cell(row=ri, column=fi, value=sanitize_excel_text(str(val)))

    ws.freeze_panes = "A2"
    out = Path(output_xlsx)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf_tpl_", suffix=".xlsx", dir=str(out.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, str(out))
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return out


def migrate_template(
    template: ExtractionTemplate,
    target_version: str,
    *,
    field_renames: dict[str, str] | None = None,
    add_fields: list[TemplateFieldSpec] | None = None,
    drop_fields: set[str] | None = None,
) -> ExtractionTemplate:
    """Milestone 37: Non-destructively migrate an ExtractionTemplate to a new semantic version."""
    renames = field_renames or {}
    drops = drop_fields or set()
    migrated_fields: list[TemplateFieldSpec] = []
    for f in template.fields:
        if f.field_name in drops:
            continue
        new_name = renames.get(f.field_name, f.field_name)
        new_cond = renames.get(f.conditional_when_field, f.conditional_when_field) if f.conditional_when_field else None
        migrated_fields.append(
            TemplateFieldSpec(
                field_name=new_name,
                data_type=f.data_type,
                page_index=f.page_index,
                region=f.region,
                anchor_id=f.anchor_id,
                relative_offset=f.relative_offset,
                required=f.required,
                regex_validator=f.regex_validator,
                min_amount=f.min_amount,
                max_amount=f.max_amount,
                conditional_when_field=new_cond,
                conditional_equals=f.conditional_equals,
            )
        )
    if add_fields:
        migrated_fields.extend(add_fields)
    return ExtractionTemplate(
        template_id=template.template_id,
        name=template.name,
        version=target_version,
        document_type=template.document_type,
        match_keywords=list(template.match_keywords),
        anchors=list(template.anchors),
        fields=migrated_fields,
        table_regions=list(template.table_regions),
        expected_aspect_ratio=template.expected_aspect_ratio,
    )


def compare_templates(tpl_a: ExtractionTemplate, tpl_b: ExtractionTemplate) -> dict[str, Any]:
    """Milestone 37: Produce a structured diff between two versions of an ExtractionTemplate."""
    a_fields = {f.field_name: f for f in tpl_a.fields}
    b_fields = {f.field_name: f for f in tpl_b.fields}
    added_fields = sorted(set(b_fields) - set(a_fields))
    removed_fields = sorted(set(a_fields) - set(b_fields))
    modified_fields = sorted(
        fn for fn in (set(a_fields) & set(b_fields)) if a_fields[fn] != b_fields[fn]
    )
    a_anchors = {a.anchor_id: a for a in tpl_a.anchors}
    b_anchors = {a.anchor_id: a for a in tpl_b.anchors}
    return {
        "templateId": tpl_a.template_id,
        "fromVersion": tpl_a.version,
        "toVersion": tpl_b.version,
        "addedFields": added_fields,
        "removedFields": removed_fields,
        "modifiedFields": modified_fields,
        "addedAnchors": sorted(set(b_anchors) - set(a_anchors)),
        "removedAnchors": sorted(set(a_anchors) - set(b_anchors)),
        "identical": not (added_fields or removed_fields or modified_fields or set(a_anchors) != set(b_anchors)),
    }


def export_template_bundle(templates: list[ExtractionTemplate], output_path: str | Path) -> Path:
    """Export a versioned library of templates to a single portable JSON bundle."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "bundleSchemaVersion": "1.0.0",
        "exportedAtUtc": datetime.now(timezone.utc).isoformat(),
        "templateCount": len(templates),
        "templates": [t.to_json_dict() for t in templates],
    }
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out


def import_template_bundle(bundle_path: str | Path) -> list[ExtractionTemplate]:
    """Import templates from a portable JSON bundle."""
    data = json.loads(Path(bundle_path).read_text(encoding="utf-8"))
    out: list[ExtractionTemplate] = []
    with tempfile.TemporaryDirectory() as td:
        for idx, tdict in enumerate(data.get("templates", [])):
            p = Path(td) / f"tpl_{idx}.json"
            p.write_text(json.dumps(tdict), encoding="utf-8")
            out.append(ExtractionTemplate.load(p))
    return out
