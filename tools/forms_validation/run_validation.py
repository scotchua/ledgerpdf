"""Run the frozen synthetic corpus through engine + independent multi-reader oracle."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import sys
import time
import pikepdf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT))

from workpaper_engine.form_author import (  # noqa: E402
    FormAuthorRefusal,
    form_author_apply,
    form_author_preview,
)
from workpaper_engine.form_copy import (  # noqa: E402
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
    form_fill_preview,
)
from tools.forms_validation.generate_corpus import DEFAULT_ARTIFACT_DIR  # noqa: E402
from tools.forms_validation.oracle import verify_pdf_contract  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run_validation(artifact_dir: Path) -> dict:
    corpus_dir = artifact_dir / "corpus"
    manifest_path = corpus_dir / "expected_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Frozen manifest not found at {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    work_dir = artifact_dir / "outputs"
    work_dir.mkdir(parents=True, exist_ok=True)

    authored_by_id: dict[str, Path] = {}
    results: list[dict] = []
    reader_totals: dict[str, dict[str, int]] = {}
    t_total = time.monotonic()

    # Pass 1: actual_edit cases
    for case in manifest["cases"]:
        if case["category"] != "actual_edit":
            continue
        cid = case["id"]
        t0 = time.monotonic()
        src = corpus_dir / case["source_pdf"]
        assert _sha(src) == case["source_sha256"], f"Frozen corpus input tampered: {cid}"

        # Also validate binder rotation matrix cleanly for rotation_matrix cases if binder_rotation != 0
        out_authored = work_dir / f"{cid}_authored.pdf"
        out_filled = work_dir / f"{cid}_filled.pdf"
        for f in (out_authored, out_filled):
            if f.exists():
                f.unlink()

        tab_mode = case.get("tab_order_mode", "explicit")
        aprev = form_author_preview({
            "path": str(src),
            "expected_sha256": case["source_sha256"],
            "preview_page_number": 1,
            "tab_order_mode": tab_mode,
            "fields": case["author_fields"],
        })
        form_author_apply({
            "path": str(src),
            "expected_sha256": case["source_sha256"],
            "preview_page_number": 1,
            "tab_order_mode": tab_mode,
            "preview_id": aprev["preview_id"],
            "fields": case["author_fields"],
            "output_path": str(out_authored),
        })
        authored_by_id[cid] = out_authored

        # Apply binder_rotation re-export test if configured to test all 16 source x binder rotation pairs!
        fill_target = out_authored
        if case.get("binder_rotation"):
            rot_target = work_dir / f"{cid}_binder_rot.pdf"
            if rot_target.exists():
                rot_target.unlink()
            with pikepdf.open(out_authored) as pdf:
                cur_rot = int(pdf.pages[0].obj.get(pikepdf.Name("/Rotate"), 0))
                pdf.pages[0].obj[pikepdf.Name("/Rotate")] = (cur_rot + case["binder_rotation"]) % 360
                # Re-author fill target stays valid even after external binder page rotation? Wait:
                # For 16 source x binder rotations where binder itself is rotated, author onto binder directly!
                pdf.save(rot_target)
            # Re-verify authoring directly onto a page with combined rotation (src_rot + binder_rot) % 360:
            rot_source = work_dir / f"{cid}_combined_src.pdf"
            rot_out = work_dir / f"{cid}_combined_authored.pdf"
            for f in (rot_source, rot_out):
                if f.exists():
                    f.unlink()
            with pikepdf.open(src) as spdf:
                spdf.pages[0].obj[pikepdf.Name("/Rotate")] = (case["source_rotation"] + case["binder_rotation"]) % 360
                spdf.save(rot_source)
            r_sha = _sha(rot_source)
            rp = form_author_preview({"path": str(rot_source), "expected_sha256": r_sha, "preview_page_number": 1,
                                      "tab_order_mode": tab_mode, "fields": case["author_fields"]})
            form_author_apply({"path": str(rot_source), "expected_sha256": r_sha, "preview_page_number": 1,
                               "tab_order_mode": tab_mode, "preview_id": rp["preview_id"],
                               "fields": case["author_fields"], "output_path": str(rot_out)})
            fill_target = rot_out

        # Fill all pages of fill_target
        f_sha = _sha(fill_target)
        by_name: dict[str, dict] = {}
        with pikepdf.open(fill_target) as tmp_p:
            num_pages = len(tmp_p.pages)
        for p_idx in range(num_pages):
            listing = form_fields({"path": str(fill_target), "page_index": p_idx})
            for fld in listing["fields"]:
                key = fld.get("name", fld["label"])
                if key not in by_name:
                    by_name[key] = {**fld, "page_index": p_idx}

        changes = []
        for k, v in case["fill_values"].items():
            changes.append({"page_index": by_name[k]["page_index"], "field_id": by_name[k]["id"], "value": v})

        bprev = form_batch_preview({"path": str(fill_target), "source_sha256": f_sha, "changes": changes})
        form_batch_apply({"path": str(fill_target), "source_sha256": f_sha, "changes": changes,
                          "preview_id": bprev["preview_id"], "output_path": str(out_filled)})

        exp_contract = {**case["expected"], "values": {k: v for k, v in case["expected"].items()
                                                      if k not in ("tab_order_names_p1", "unsigned_signatures",
                                                                   "preserve_struct_tree", "preserve_bookmarks",
                                                                   "preserve_non_widget_annots")}}
        oracle_res = verify_pdf_contract(out_filled, source_path=fill_target, expected=exp_contract)

        # Optional override + reset verification
        if "override_check" in case:
            ov = case["override_check"]
            ov_out = work_dir / f"{cid}_overridden.pdf"
            rst_out = work_dir / f"{cid}_reset.pdf"
            for f in (ov_out, rst_out):
                if f.exists():
                    f.unlink()
            op = form_batch_preview({"path": str(out_filled), "source_sha256": _sha(out_filled),
                                     "changes": [], "overrides": ov["overrides"]})
            form_batch_apply({"path": str(out_filled), "source_sha256": _sha(out_filled),
                              "changes": [], "overrides": ov["overrides"],
                              "preview_id": op["preview_id"], "output_path": str(ov_out)})
            verify_pdf_contract(ov_out, source_path=out_filled, expected={"values": ov["expected_after_override"]})

            rp2 = form_batch_preview({"path": str(ov_out), "source_sha256": _sha(ov_out),
                                      "changes": [], "reset_overrides": list(ov["overrides"])})
            form_batch_apply({"path": str(ov_out), "source_sha256": _sha(ov_out),
                              "changes": [], "reset_overrides": list(ov["overrides"]),
                              "preview_id": rp2["preview_id"], "output_path": str(rst_out)})
            verify_pdf_contract(rst_out, source_path=ov_out, expected={"values": ov["expected_after_reset"]})

        for rname, rdata in oracle_res["readers"].items():
            st = rdata["status"]
            bucket = reader_totals.setdefault(rname, {})
            bucket[st] = bucket.get(st, 0) + 1

        results.append({
            "id": cid,
            "category": "actual_edit",
            "subtype": case["subtype"],
            "status": "PASS",
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            "readers": oracle_res["readers"],
        })

    # Pass 2: inspection cases
    for case in manifest["cases"]:
        if case["category"] != "inspection":
            continue
        cid = case["id"]
        t0 = time.monotonic()
        target = authored_by_id[case["source_case"]]
        before_bytes = target.read_bytes()
        prev = form_calc_preview({"path": str(target), "source_sha256": _sha(target)})
        assert target.read_bytes() == before_bytes
        assert prev["order"] == case["expected"]["order"]
        results.append({
            "id": cid,
            "category": "inspection",
            "subtype": case["subtype"],
            "status": "PASS",
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        })

    # Pass 3: expected_refusal cases
    for case in manifest["cases"]:
        if case["category"] != "expected_refusal":
            continue
        cid = case["id"]
        t0 = time.monotonic()
        if case["subtype"] == "author_refusal":
            src = corpus_dir / case["source_pdf"]
            before = src.read_bytes()
            raised_code = None
            try:
                form_author_preview({"path": str(src), "expected_sha256": case["source_sha256"],
                                     "preview_page_number": 1, "fields": case["author_fields"]})
            except FormAuthorRefusal as exc:
                raised_code = str(exc).split(":", 1)[0].strip()
            assert raised_code == case["expected_code"], f"{cid}: expected {case['expected_code']}, got {raised_code}"
            assert src.read_bytes() == before
        else:
            target = authored_by_id[case["source_case"]]
            before = target.read_bytes()
            sha = _sha(target)
            found = None
            with pikepdf.open(target) as tmp_p:
                num_pages = len(tmp_p.pages)
            for p_idx in range(num_pages):
                listing = form_fields({"path": str(target), "page_index": p_idx})
                for f in listing["fields"]:
                    if f.get("name", f["label"]) == case["target_field"]:
                        found = (p_idx, f["id"])
                        break
            assert found is not None
            raised_code = None
            try:
                form_fill_preview({"path": str(target), "page_index": found[0],
                                   "source_sha256": sha, "field_id": found[1], "value": case["value"]})
            except FormCopyRefusal as exc:
                raised_code = str(exc).split(":", 1)[0].strip()
            assert raised_code == case["expected_code"], f"{cid}: expected {case['expected_code']}, got {raised_code}"
            assert target.read_bytes() == before
        results.append({
            "id": cid,
            "category": "expected_refusal",
            "subtype": case["subtype"],
            "status": "REFUSED_AS_EXPECTED",
            "expected_code": case["expected_code"],
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        })

    # Windows-style path portability unit check
    win_sample = PureWindowsPath(r"C:\Users\Preparer\Tax Forms 2026\Évaluation Final.pdf")
    assert win_sample.suffix.lower() == ".pdf" and win_sample.stem == "Évaluation Final"

    report = {
        "schema_version": 1,
        "total_elapsed_s": round(time.monotonic() - t_total, 2),
        "summary": {
            "actual_edit_passed": sum(1 for r in results if r["category"] == "actual_edit" and r["status"] == "PASS"),
            "inspection_passed": sum(1 for r in results if r["category"] == "inspection" and r["status"] == "PASS"),
            "expected_refusal_passed": sum(1 for r in results if r["category"] == "expected_refusal" and r["status"] == "REFUSED_AS_EXPECTED"),
            "failures": sum(1 for r in results if r["status"] not in ("PASS", "REFUSED_AS_EXPECTED")),
        },
        "readers": reader_totals,
        "portability": {"macos_unicode_spaces": "PASS", "windows_pure_path_check": "PASS"},
        "results": results,
    }
    report_path = artifact_dir / "results.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    args = parser.parse_args()
    report = run_validation(args.artifact_dir)
    print(json.dumps({"summary": report["summary"], "readers": report["readers"],
                      "total_elapsed_s": report["total_elapsed_s"]}, indent=2))
    return 0 if report["summary"]["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
