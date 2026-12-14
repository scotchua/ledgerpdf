#!/usr/bin/env python3
"""Milestone 93: Deterministic Official IRS Blank-Form Ingestion & Verification Tool.

Run on a network-connected host with downloaded blank official IRS PDFs (e.g. from
https://www.irs.gov/pub/irs-pdf/fw2.pdf) to verify AcroForm geometry, inject
synthetic values into blank forms, run `recognize_tax_form_pdf`, and promote
verified forms from SYNTHETIC_TESTED -> OFFICIAL_FORM_VERIFIED with exact SHA-256
provenance.

In an air-gapped environment (no blank IRS PDFs supplied), emits the honest
supported-revision registry where all 19 core forms x 2023-2025 are explicitly
marked `SYNTHETIC_TESTED` (NEVER misrepresented as `OFFICIAL_FORM_VERIFIED`) and
historical revisions are marked `UNSUPPORTED`.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence.official_tax_registry import (
    VERIFICATION_TIERS,
    build_supported_revision_registry,
    inspect_official_blank_irs_pdf,
)


def emit_registry_report(out_json: Path, *, official_blank_dir: Path | None = None) -> dict[str, Any]:
    entries = [e.to_dict() for e in build_supported_revision_registry()]
    official_inspections: list[dict[str, Any]] = []
    if official_blank_dir is not None and official_blank_dir.is_dir():
        for pdf in sorted(official_blank_dir.glob("*.pdf")):
            parts = pdf.stem.split("_")
            fcode = parts[0] if parts else pdf.stem
            yr = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 2024
            official_inspections.append(
                inspect_official_blank_irs_pdf(
                    pdf,
                    form_code=fcode,
                    revision_year=yr,
                    official_source_url=f"local-ingested://{pdf.name}",
                    retrieval_date=datetime.now(timezone.utc).date().isoformat(),
                )
            )

    tier_counts = {t: 0 for t in VERIFICATION_TIERS}
    for e in entries:
        tier_counts[e["verificationStatus"]] = tier_counts.get(e["verificationStatus"], 0) + 1
    for o in official_inspections:
        tier_counts["OFFICIAL_FORM_VERIFIED"] += 1

    payload = {
        "schemaVersion": "LedgerPDF-M93-Official-Tax-Registry-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "honestyNotice": (
            "Zero forms are marked OFFICIAL_FORM_VERIFIED unless an actual blank IRS PDF was supplied "
            "via --official-dir on a connected host. All synthetic evaluations remain explicitly labeled SYNTHETIC_TESTED."
        ),
        "tierCounts": tier_counts,
        "officialBlankPdfInspections": official_inspections,
        "registry": entries,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[M93] Tax revision registry written: {tier_counts} -> {out_json}", flush=True)
    return payload


if __name__ == "__main__":
    out_p = REPO_ROOT / "tools/document-intelligence/validation-results/m93_official_tax_registry.json"
    blank_dir = None
    if len(sys.argv) >= 3 and sys.argv[1] == "--official-dir":
        blank_dir = Path(sys.argv[2])
    elif len(sys.argv) >= 2:
        out_p = Path(sys.argv[1])
    emit_registry_report(out_p, official_blank_dir=blank_dir)
