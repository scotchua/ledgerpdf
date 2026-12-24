"""Portable manifest resolution, SHA-256 verification, and integrity checks for Validation Lab."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import shutil
from typing import Any


MANIFEST_FILENAMES: dict[str, str] = {
    "main": "main_manifest.json",
    "heldout": "heldout_manifest.json",
}

EXPECTED_MANIFEST_SPLIT_FIELD: dict[str, set[str]] = {
    "main": {"main"},
    "heldout": {"heldout", "heldout_frozen"},
}


class ManifestIntegrityError(ValueError):
    """Structured fail-closed error raised when manifest or corpus integrity checks fail."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = details or {}


def _check_clean_rel_posix(raw: str, doc_id: str) -> str:
    if "\\" in raw:
        raise ManifestIntegrityError(
            "PATH_OUTSIDE_ROOT",
            f"Backslash path '{raw}' in record '{doc_id}' is not a portable POSIX relative path.",
            {"docId": doc_id, "rawPath": raw},
        )
    posix = PurePosixPath(raw)
    if posix.is_absolute() or (len(raw) >= 2 and raw[1] == ":"):
        raise ManifestIntegrityError(
            "PATH_OUTSIDE_ROOT",
            f"Absolute path '{raw}' in record '{doc_id}' is not allowed in strict portable mode.",
            {"docId": doc_id, "rawPath": raw},
        )
    if ".." in posix.parts or any(part == "" for part in posix.parts):
        raise ManifestIntegrityError(
            "PATH_OUTSIDE_ROOT",
            f"Path traversal or empty segment in '{raw}' for record '{doc_id}'.",
            {"docId": doc_id, "rawPath": raw},
        )
    return str(posix)


def resolve_record_path(
    artifacts_root: Path,
    record: dict[str, Any],
    *,
    allow_legacy_path_remap: bool = True,
) -> tuple[Path, str]:
    """Resolve and validate a corpus record's PDF path strictly inside ``artifacts_root``.

    Returns ``(resolved_path, normalized_relative_posix_path)``.
    Never reads or checks the original legacy absolute path on disk when remapping.
    """
    doc_id = str(record.get("docId") or "<unknown>")
    split = str(record.get("split") or "")
    cat = str(record.get("category") or "")

    rel_raw = record.get("relPath")
    path_raw = record.get("path")

    rel_posix: str
    if isinstance(rel_raw, str) and rel_raw.strip():
        rel_posix = _check_clean_rel_posix(rel_raw.strip(), doc_id)
    elif isinstance(path_raw, str) and path_raw.strip():
        p_str = path_raw.strip()
        if p_str.startswith("/") or "\\" in p_str or (len(p_str) >= 2 and p_str[1] == ":"):
            if not allow_legacy_path_remap:
                raise ManifestIntegrityError(
                    "PATH_OUTSIDE_ROOT",
                    f"Absolute legacy path '{p_str}' rejected in strict portable mode for '{doc_id}'.",
                    {"docId": doc_id, "path": p_str},
                )
            marker = f"/{split}_corpus/"
            if marker not in p_str:
                raise ManifestIntegrityError(
                    "PATH_OUTSIDE_ROOT",
                    f"Legacy path '{p_str}' for '{doc_id}' cannot be mapped to split '{split}_corpus'.",
                    {"docId": doc_id, "path": p_str, "split": split},
                )
            suffix = f"{split}_corpus/" + p_str.split(marker, 1)[1]
            rel_posix = _check_clean_rel_posix(suffix, doc_id)
        else:
            rel_posix = _check_clean_rel_posix(p_str, doc_id)
    else:
        raise ManifestIntegrityError(
            "MISSING_FILE",
            f"Record '{doc_id}' has neither 'relPath' nor 'path'.",
            {"docId": doc_id},
        )

    expected_prefix = f"{split}_corpus/{cat}/"
    if not rel_posix.startswith(expected_prefix):
        raise ManifestIntegrityError(
            "SPLIT_MEMBERSHIP_MISMATCH",
            f"Record '{doc_id}' relative path '{rel_posix}' does not belong to '{expected_prefix}'.",
            {"docId": doc_id, "relPath": rel_posix, "expectedPrefix": expected_prefix},
        )

    root_resolved = artifacts_root.resolve(strict=True)
    candidate = artifacts_root / rel_posix

    # Check symlink / resolved location before testing existence so outside symlinks fail as PATH_OUTSIDE_ROOT
    resolved_no_strict = candidate.resolve(strict=False)
    if not resolved_no_strict.is_relative_to(root_resolved):
        raise ManifestIntegrityError(
            "PATH_OUTSIDE_ROOT",
            f"Resolved path '{resolved_no_strict}' escapes artifacts root '{root_resolved}'.",
            {"docId": doc_id, "resolved": str(resolved_no_strict)},
        )

    if not candidate.exists() or not candidate.is_file():
        raise ManifestIntegrityError(
            "MISSING_FILE",
            f"Corpus fixture missing at '{candidate}'.",
            {"docId": doc_id, "relPath": rel_posix},
        )

    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root_resolved):
        raise ManifestIntegrityError(
            "PATH_OUTSIDE_ROOT",
            f"Resolved file '{resolved}' is outside artifacts root '{root_resolved}'.",
            {"docId": doc_id, "resolved": str(resolved)},
        )

    return resolved, rel_posix


def validate_and_load_manifests(
    artifacts_root: Path,
    *,
    splits: tuple[str, ...] = ("main", "heldout"),
    verify_sha256: bool = True,
    allow_legacy_path_remap: bool = True,
    check_extra_files: bool = True,
) -> dict[str, Any]:
    """Validate manifest schema, split membership, uniqueness, containment, and SHA-256 bytes."""
    if not artifacts_root.exists() or not artifacts_root.is_dir():
        raise ManifestIntegrityError(
            "MISSING_ROOT",
            f"Artifacts root does not exist: '{artifacts_root}'.",
            {"artifactsRoot": str(artifacts_root)},
        )
    root_resolved = artifacts_root.resolve(strict=True)
    manifests_dir = root_resolved / "manifests"
    if not manifests_dir.is_dir():
        raise ManifestIntegrityError(
            "MISSING_MANIFESTS_DIR",
            f"Missing manifests directory: '{manifests_dir}'.",
            {"manifestsDir": str(manifests_dir)},
        )

    seen_doc_ids: set[str] = set()
    seen_rel_paths: set[str] = set()
    seen_resolved_paths: set[Path] = set()
    seen_declared_shas: set[str] = set()
    seen_actual_shas: set[str] = set()

    loaded_splits: dict[str, dict[str, Any]] = {}
    records_out: list[dict[str, Any]] = []

    for split_name in splits:
        if split_name not in MANIFEST_FILENAMES:
            raise ManifestIntegrityError("INVALID_SPLIT", f"Unknown split '{split_name}'.")
        m_path = manifests_dir / MANIFEST_FILENAMES[split_name]
        if not m_path.is_file():
            raise ManifestIntegrityError("MISSING_MANIFEST", f"Manifest not found: '{m_path}'.")
        manifest = json.loads(m_path.read_text(encoding="utf-8"))

        manifest_split = str(manifest.get("split") or "")
        if manifest_split not in EXPECTED_MANIFEST_SPLIT_FIELD[split_name]:
            raise ManifestIntegrityError(
                "SPLIT_MEMBERSHIP_MISMATCH",
                f"Manifest '{m_path.name}' declares split='{manifest_split}', expected {EXPECTED_MANIFEST_SPLIT_FIELD[split_name]}.",
                {"manifest": m_path.name, "declaredSplit": manifest_split},
            )

        recs = manifest.get("records")
        if not isinstance(recs, list):
            raise ManifestIntegrityError("INVALID_MANIFEST", f"Manifest '{m_path.name}' missing 'records' list.")
        if manifest.get("totalDocs") != len(recs):
            raise ManifestIntegrityError(
                "COUNT_MISMATCH",
                f"Manifest '{m_path.name}' totalDocs={manifest.get('totalDocs')} != len(records)={len(recs)}.",
            )

        split_resolved_paths: set[Path] = set()
        split_records: list[dict[str, Any]] = []

        for rec in recs:
            if not isinstance(rec, dict):
                raise ManifestIntegrityError("INVALID_RECORD", "Manifest record must be an object.")
            doc_id = str(rec.get("docId") or "")
            if not doc_id:
                raise ManifestIntegrityError("INVALID_RECORD", "Manifest record missing docId.")
            if doc_id in seen_doc_ids:
                raise ManifestIntegrityError("DUPLICATE_DOC_ID", f"Duplicate docId '{doc_id}'.", {"docId": doc_id})
            seen_doc_ids.add(doc_id)

            rec_split = str(rec.get("split") or "")
            if rec_split != split_name:
                raise ManifestIntegrityError(
                    "SPLIT_MEMBERSHIP_MISMATCH",
                    f"Record '{doc_id}' in {m_path.name} has split='{rec_split}' instead of '{split_name}'.",
                    {"docId": doc_id, "recordSplit": rec_split, "manifestSplit": split_name},
                )

            declared_sha = str(rec.get("sha256") or "").lower()
            if len(declared_sha) != 64:
                raise ManifestIntegrityError("INVALID_SHA256", f"Record '{doc_id}' has invalid sha256 '{declared_sha}'.")
            if declared_sha in seen_declared_shas:
                raise ManifestIntegrityError(
                    "DUPLICATE_SHA256",
                    f"Duplicate declared sha256 '{declared_sha}' on '{doc_id}'.",
                    {"docId": doc_id, "sha256": declared_sha},
                )
            seen_declared_shas.add(declared_sha)

            resolved, rel_posix = resolve_record_path(
                root_resolved,
                rec,
                allow_legacy_path_remap=allow_legacy_path_remap,
            )
            if rel_posix in seen_rel_paths:
                raise ManifestIntegrityError("DUPLICATE_PATH", f"Duplicate relative path '{rel_posix}'.", {"relPath": rel_posix})
            seen_rel_paths.add(rel_posix)

            if resolved in seen_resolved_paths:
                raise ManifestIntegrityError("DUPLICATE_PATH", f"Duplicate resolved file '{resolved}'.", {"resolved": str(resolved)})
            seen_resolved_paths.add(resolved)
            split_resolved_paths.add(resolved)

            if verify_sha256:
                actual_sha = sha256(resolved.read_bytes()).hexdigest().lower()
                if actual_sha != declared_sha:
                    raise ManifestIntegrityError(
                        "SHA256_MISMATCH",
                        f"SHA-256 mismatch for '{doc_id}' ({rel_posix}): expected {declared_sha}, got {actual_sha}.",
                        {"docId": doc_id, "relPath": rel_posix, "expected": declared_sha, "actual": actual_sha},
                    )
                if actual_sha in seen_actual_shas:
                    raise ManifestIntegrityError(
                        "DUPLICATE_SHA256",
                        f"Duplicate file content SHA-256 '{actual_sha}' for '{doc_id}'.",
                        {"docId": doc_id, "sha256": actual_sha},
                    )
                seen_actual_shas.add(actual_sha)

            enriched = dict(rec)
            enriched["relPath"] = rel_posix
            enriched["resolvedPath"] = str(resolved)
            split_records.append(enriched)
            records_out.append(enriched)

        if check_extra_files:
            split_dir = root_resolved / f"{split_name}_corpus"
            if not split_dir.is_dir():
                raise ManifestIntegrityError("MISSING_SPLIT_DIR", f"Missing split directory '{split_dir}'.")
            disk_pdfs = {p.resolve(strict=True) for p in split_dir.rglob("*.pdf") if p.is_file()}
            extra = disk_pdfs - split_resolved_paths
            if extra:
                sample = sorted(str(p) for p in extra)[:5]
                raise ManifestIntegrityError(
                    "EXTRA_CORPUS_FILES",
                    f"Found {len(extra)} unmanifested PDF(s) in '{split_dir}': {sample}",
                    {"extraCount": len(extra), "sample": sample},
                )

        loaded_splits[split_name] = {
            "manifest": manifest,
            "records": split_records,
        }

    return {
        "artifactsRoot": str(root_resolved),
        "totalDocs": len(records_out),
        "splits": loaded_splits,
        "records": records_out,
    }


def export_portable_corpus(
    src_root: Path,
    dst_root: Path,
    *,
    splits: tuple[str, ...] = ("main", "heldout"),
    verify_src_sha256: bool = True,
    clean: bool = False,
) -> dict[str, Any]:
    """Copy a corpus verbatim to ``dst_root`` and emit portable relative-path v2 manifests."""
    validated = validate_and_load_manifests(
        src_root,
        splits=splits,
        verify_sha256=verify_src_sha256,
        allow_legacy_path_remap=True,
        check_extra_files=True,
    )

    if clean and dst_root.exists():
        shutil.rmtree(dst_root)
    (dst_root / "manifests").mkdir(parents=True, exist_ok=True)

    for split_name in splits:
        src_split = validated["splits"][split_name]
        manifest = dict(src_split["manifest"])
        portable_records: list[dict[str, Any]] = []
        for rec in src_split["records"]:
            rel_posix = rec["relPath"]
            src_file = Path(rec["resolvedPath"])
            dst_file = dst_root / rel_posix
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)

            new_rec = {k: v for k, v in rec.items() if k != "resolvedPath"}
            new_rec["relPath"] = rel_posix
            new_rec["path"] = rel_posix
            portable_records.append(new_rec)

        manifest["manifestVersion"] = 2
        manifest["portable"] = True
        manifest["records"] = portable_records
        out_manifest = dst_root / "manifests" / MANIFEST_FILENAMES[split_name]
        out_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Self-verify destination strictly with legacy remap disabled
    verified = validate_and_load_manifests(
        dst_root,
        splits=splits,
        verify_sha256=True,
        allow_legacy_path_remap=False,
        check_extra_files=True,
    )
    return {
        "sourceRoot": validated["artifactsRoot"],
        "portableRoot": verified["artifactsRoot"],
        "totalDocs": verified["totalDocs"],
        "splits": list(splits),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or export a portable LedgerPDF validation corpus.")
    parser.add_argument("--validate", type=Path, help="Validate manifests and corpus bytes at this root.")
    parser.add_argument("--export-from", type=Path, help="Read-only source corpus root to export.")
    parser.add_argument("--to", type=Path, help="Destination root for portable export.")
    parser.add_argument("--splits", default="main,heldout", help="Comma-separated splits (default: main,heldout).")
    parser.add_argument("--strict-portable", action="store_true", help="Reject legacy absolute manifest paths.")
    parser.add_argument("--clean", action="store_true", help="Clean destination root before export.")
    args = parser.parse_args()

    splits = tuple(s.strip() for s in args.splits.split(",") if s.strip())
    if args.export_from:
        if not args.to:
            raise SystemExit("--to is required with --export-from")
        info = export_portable_corpus(args.export_from, args.to, splits=splits, clean=args.clean)
        print(json.dumps(info, indent=2))
        return 0
    if args.validate:
        info = validate_and_load_manifests(
            args.validate,
            splits=splits,
            verify_sha256=True,
            allow_legacy_path_remap=not args.strict_portable,
            check_extra_files=True,
        )
        print(json.dumps({"ok": True, "artifactsRoot": info["artifactsRoot"], "totalDocs": info["totalDocs"]}, indent=2))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
