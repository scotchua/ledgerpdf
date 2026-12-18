"""Run the frozen synthetic corpus through engine + independent multi-reader oracle.

Never uses bare `assert` so checks run identically under `python -O`.
Captures every case outcome explicitly via try/except and exits 1 if failures > 0.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import sys
import tempfile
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


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _assert_readers_passed(oracle_res: dict, cid: str) -> None:
    required = {"pypdf", "pypdfium2", "poppler"}
    if sys.platform == "darwin":
        required.add("pdfkit")
    readers = oracle_res.get("readers", {})
    for rname in required:
        st = (readers.get(rname) or {}).get("status")
        _require(st == "PASS", f"{cid}: reader {rname} reported {st}")


def run_validation(artifact_dir: Path, manifest_override: Path | None = None) -> dict:
    corpus_dir = artifact_dir / "corpus"
    manifest_path = manifest_override or (corpus_dir / "expected_manifest.json")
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
        try:
            src = corpus_dir / case["source_pdf"]
            _require(_sha(src) == case["source_sha256"], f"Frozen corpus input tampered: {cid}")
            src_before_bytes = src.read_bytes()

            effective_src = src
            effective_sha = case["source_sha256"]

            out_authored = work_dir / f"{cid}_authored.pdf"
            out_filled = work_dir / f"{cid}_filled.pdf"
            for f in (out_authored, out_filled):
                if f.exists():
                    f.unlink()

            tab_mode = case.get("tab_order_mode", "explicit")
            aprev = form_author_preview({
                "path": str(effective_src),
                "expected_sha256": effective_sha,
                "preview_page_number": 1,
                "tab_order_mode": tab_mode,
                "fields": case["author_fields"],
            })
            form_author_apply({
                "path": str(effective_src),
                "expected_sha256": effective_sha,
                "preview_page_number": 1,
                "tab_order_mode": tab_mode,
                "preview_id": aprev["preview_id"],
                "fields": case["author_fields"],
                "output_path": str(out_authored),
            })
            _require(src.read_bytes() == src_before_bytes, f"{cid}: original corpus input mutated on author")

            fill_target = out_authored
            if case.get("post_author_rotate"):
                rot_angle = int(case["post_author_rotate"])
                rot_pdf = work_dir / f"{cid}_rotated.pdf"
                with pikepdf.open(out_authored) as rp:
                    rp.pages[0].obj[pikepdf.Name("/Rotate")] = rot_angle
                    rp.save(rot_pdf)
                fill_target = rot_pdf

            authored_by_id[cid] = fill_target

            # Fill all pages of fill_target and verify input PDF remains byte-identical
            authored_bytes = fill_target.read_bytes()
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

            changes = [
                {"page_index": by_name[k]["page_index"], "field_id": by_name[k]["id"], "value": v}
                for k, v in case["fill_values"].items()
            ]
            bprev = form_batch_preview({"path": str(fill_target), "source_sha256": f_sha, "changes": changes})
            form_batch_apply({
                "path": str(fill_target), "source_sha256": f_sha, "changes": changes,
                "preview_id": bprev["preview_id"], "output_path": str(out_filled),
            })
            _require(fill_target.read_bytes() == authored_bytes, f"{cid}: authored PDF mutated on fill")

            exp_contract = {
                **case["expected"],
                "values": {
                    k: v for k, v in case["expected"].items()
                    if k not in ("tab_order_names_p1", "unsigned_signatures",
                                 "preserve_struct_tree", "preserve_bookmarks",
                                 "preserve_non_widget_annots", "page_geometry",
                                 "widget_display_rects")
                },
            }
            oracle_res = verify_pdf_contract(out_filled, source_path=fill_target, expected=exp_contract)
            _assert_readers_passed(oracle_res, cid)

            if "override_check" in case:
                ov = case["override_check"]
                ov_out = work_dir / f"{cid}_overridden.pdf"
                rst_out = work_dir / f"{cid}_reset.pdf"
                for f in (ov_out, rst_out):
                    if f.exists():
                        f.unlink()
                filled_bytes = out_filled.read_bytes()
                op = form_batch_preview({
                    "path": str(out_filled), "source_sha256": _sha(out_filled),
                    "changes": [], "overrides": ov["overrides"],
                })
                form_batch_apply({
                    "path": str(out_filled), "source_sha256": _sha(out_filled),
                    "changes": [], "overrides": ov["overrides"],
                    "preview_id": op["preview_id"], "output_path": str(ov_out),
                })
                _require(out_filled.read_bytes() == filled_bytes, f"{cid}: filled PDF mutated on override")
                ov_oracle = verify_pdf_contract(ov_out, source_path=out_filled, expected={"values": ov["expected_after_override"]})
                _assert_readers_passed(ov_oracle, f"{cid}:override")

                ov_bytes = ov_out.read_bytes()
                rp2 = form_batch_preview({
                    "path": str(ov_out), "source_sha256": _sha(ov_out),
                    "changes": [], "reset_overrides": list(ov["overrides"]),
                })
                form_batch_apply({
                    "path": str(ov_out), "source_sha256": _sha(ov_out),
                    "changes": [], "reset_overrides": list(ov["overrides"]),
                    "preview_id": rp2["preview_id"], "output_path": str(rst_out),
                })
                _require(ov_out.read_bytes() == ov_bytes, f"{cid}: overridden PDF mutated on reset")
                rst_oracle = verify_pdf_contract(rst_out, source_path=ov_out, expected={"values": ov["expected_after_reset"]})
                _assert_readers_passed(rst_oracle, f"{cid}:reset")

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
        except Exception as exc:
            results.append({
                "id": cid,
                "category": "actual_edit",
                "subtype": case.get("subtype", "unknown"),
                "status": "FAIL",
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            })

    # Pass 2: inspection cases
    for case in manifest["cases"]:
        if case["category"] != "inspection":
            continue
        cid = case["id"]
        t0 = time.monotonic()
        try:
            _require(case["source_case"] in authored_by_id, f"{cid}: prerequisite case failed")
            target = authored_by_id[case["source_case"]]
            before_bytes = target.read_bytes()
            prev = form_calc_preview({"path": str(target), "source_sha256": _sha(target)})
            _require(target.read_bytes() == before_bytes, f"{cid}: target mutated during calc preview")
            _require(prev["order"] == case["expected"]["order"], f"{cid}: order {prev['order']} != {case['expected']['order']}")
            results.append({
                "id": cid,
                "category": "inspection",
                "subtype": case["subtype"],
                "status": "PASS",
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            })
        except Exception as exc:
            results.append({
                "id": cid,
                "category": "inspection",
                "subtype": case.get("subtype", "unknown"),
                "status": "FAIL",
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            })

    # Pass 3: expected_refusal cases
    for case in manifest["cases"]:
        if case["category"] != "expected_refusal":
            continue
        cid = case["id"]
        t0 = time.monotonic()
        try:
            if case["subtype"] == "author_refusal":
                src = corpus_dir / case["source_pdf"]
                before = src.read_bytes()
                raised_code = None
                try:
                    form_author_preview({
                        "path": str(src), "expected_sha256": case["source_sha256"],
                        "preview_page_number": 1, "fields": case["author_fields"],
                    })
                except FormAuthorRefusal as exc:
                    raised_code = str(exc).split(":", 1)[0].strip()
                _require(raised_code == case["expected_code"], f"{cid}: expected {case['expected_code']}, got {raised_code}")
                _require(src.read_bytes() == before, f"{cid}: source mutated on refusal")
            else:
                _require(case["source_case"] in authored_by_id, f"{cid}: prerequisite case failed")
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
                _require(found is not None, f"{cid}: field {case['target_field']} not found")
                if found is None:
                    raise AssertionError("unreachable")
                raised_code = None
                raised_msg = ""
                try:
                    if case["subtype"] in ("batch_refusal", "override_refusal"):
                        form_batch_preview({
                            "path": str(target), "source_sha256": sha,
                            "changes": [] if case["subtype"] == "override_refusal" else [
                                {"page_index": found[0], "field_id": found[1], "value": case["value"]}
                            ],
                            **({"overrides": case["overrides"]} if "overrides" in case else {}),
                        })
                    else:
                        form_fill_preview({
                            "path": str(target), "page_index": found[0],
                            "source_sha256": sha, "field_id": found[1], "value": case["value"],
                        })
                except FormCopyRefusal as exc:
                    raised_msg = str(exc)
                    raised_code = raised_msg.split(":", 1)[0].strip()
                _require(raised_code == case["expected_code"], f"{cid}: expected {case['expected_code']}, got {raised_code} ({raised_msg})")
                if "expected_msg" in case:
                    _require(case["expected_msg"].lower() in raised_msg.lower(), f"{cid}: message '{raised_msg}' missing '{case['expected_msg']}'")
                _require(target.read_bytes() == before, f"{cid}: target mutated on refusal")
            results.append({
                "id": cid,
                "category": "expected_refusal",
                "subtype": case["subtype"],
                "status": "REFUSED_AS_EXPECTED",
                "expected_code": case["expected_code"],
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            })
        except Exception as exc:
            results.append({
                "id": cid,
                "category": "expected_refusal",
                "subtype": case.get("subtype", "unknown"),
                "status": "FAIL",
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
            })

    # Real runtime portability checks (never hardcoded)
    uni_status = "PASS"
    try:
        with tempfile.TemporaryDirectory(prefix="portability Éval ") as td:
            uni_target = Path(td) / "Évaluation 2026.pdf"
            any_filled = next(work_dir.glob("portability_spaces_unicode_filled.pdf"), None)
            if any_filled is None:
                raise AssertionError("missing portability_spaces_unicode output")
            uni_target.write_bytes(any_filled.read_bytes())
            res = form_fields({"path": str(uni_target), "page_index": 0})
            _require(res["field_count"] == 2, f"expected 2 fields in Unicode copy, got {res['field_count']}")
    except Exception as exc:
        uni_status = f"FAIL: {exc}"

    win_status = "PASS"
    try:
        win_sample = PureWindowsPath(r"C:\Users\Preparer\Tax Forms 2026\Évaluation Final.pdf")
        _require(win_sample.suffix.lower() == ".pdf" and win_sample.stem == "Évaluation Final", "PureWindowsPath parse failed")
    except Exception as exc:
        win_status = f"FAIL: {exc}"

    portability_failures = (0 if uni_status == "PASS" else 1) + (0 if win_status == "PASS" else 1)
    report = {
        "schema_version": 2,
        "total_elapsed_s": round(time.monotonic() - t_total, 2),
        "summary": {
            "actual_edit_passed": sum(1 for r in results if r["category"] == "actual_edit" and r["status"] == "PASS"),
            "inspection_passed": sum(1 for r in results if r["category"] == "inspection" and r["status"] == "PASS"),
            "expected_refusal_passed": sum(1 for r in results if r["category"] == "expected_refusal" and r["status"] == "REFUSED_AS_EXPECTED"),
            "failures": sum(1 for r in results if r["status"] not in ("PASS", "REFUSED_AS_EXPECTED")) + portability_failures,
        },
        "readers": reader_totals,
        "portability": {"macos_unicode_spaces": uni_status, "windows_pure_path_syntax_only": win_status},
        "results": results,
    }
    report_path = artifact_dir / "results.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args()
    report = run_validation(args.artifact_dir, args.manifest)
    print(json.dumps({"summary": report["summary"], "readers": report["readers"],
                      "total_elapsed_s": report["total_elapsed_s"]}, indent=2))
    return 0 if report["summary"]["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
