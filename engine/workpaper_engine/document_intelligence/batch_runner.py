"""Milestone 16: Industrial Batch Processing Engine & End-to-End Automation Recipes.

Provides a crash-recoverable SQLite-checkpointed batch queue runner with:
- Priority queue ordering
- Concurrent worker pool (`ThreadPoolExecutor`)
- Pause, resume, and cooperative cancellation
- Automatic retries with failure isolation (one corrupt PDF never aborts batch)
- SHA-256 content deduplication (avoid redundant processing of identical files)
- Real-time progress & ETA telemetry
- Two named accounting automation recipes (preserving all originals untouched):
  1. `run_accounting_pipeline_recipe` (analyze -> OCR -> tables -> financial validation -> Excel -> exception inventory)
  2. `run_tax_organizer_recipe` (packet separation -> 19-form US tax recognition -> PII-redacted summary & organized folders)
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import ProgressCallback, emit_progress
from .export_excel import ExcelExportOptions, export_pdf_to_excel
from .financial import analyze_financial_pdf
from .separation import SeparationReviewSession, detect_document_boundaries
from .tax_forms import recognize_tax_form_pdf, redact_tax_pii


@dataclass
class BatchItem:
    item_id: str
    file_path: str
    priority: int = 0
    file_sha256: str = ""
    status: str = "pending"  # pending | running | completed | deduplicated | failed | cancelled
    attempts: int = 0
    error: str = ""
    result_json: str = "{}"


class BatchQueueRunner:
    """Crash-recoverable, SQLite-backed priority batch runner with SHA-256 deduplication."""

    def __init__(
        self,
        checkpoint_db: str | Path,
        *,
        max_workers: int = 4,
        max_retries: int = 1,
    ) -> None:
        self.db_path = Path(checkpoint_db)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_workers = max(1, min(16, max_workers))
        self.max_retries = max(0, max_retries)
        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._pause_event.set()  # set == running, cleared == paused
        self._cancel_event = threading.Event()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a WAL connection that commits on success, rolls back on error, and always closes.

        Deterministic close matters on Windows, where an unclosed handle keeps the
        checkpoint DB (and its -wal/-shm sidecars) locked until garbage collection.
        """
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_items (
                    item_id TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    file_sha256 TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    updated_utc TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def enqueue(self, paths: list[str | Path], *, priority: int = 0) -> int:
        now = datetime.now(timezone.utc).isoformat()
        added = 0
        with self._lock, self._connect() as conn:
            for idx, p in enumerate(paths):
                fp = Path(p)
                item_id = hashlib.sha256(f"{fp.resolve()}::{idx}".encode("utf-8")).hexdigest()[:16]
                sha = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.exists() and fp.is_file() else ""
                cur = conn.execute("SELECT item_id FROM batch_items WHERE item_id = ?", (item_id,))
                if cur.fetchone() is None:
                    conn.execute(
                        "INSERT INTO batch_items (item_id, file_path, priority, file_sha256, status, attempts, error, result_json, updated_utc) VALUES (?, ?, ?, ?, 'pending', 0, '', '{}', ?)",
                        (item_id, str(fp), priority, sha, now),
                    )
                    added += 1
            conn.commit()
        return added

    def pause(self) -> None:
        self._pause_event.clear()

    def resume(self) -> None:
        self._pause_event.set()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._pause_event.set()

    def _update_item(self, item_id: str, *, status: str, attempts: int, error: str = "", result: dict[str, Any] | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE batch_items SET status = ?, attempts = ?, error = ?, result_json = ?, updated_utc = ? WHERE item_id = ?",
                (status, attempts, redact_tax_pii(error), json.dumps(result or {}), now, item_id),
            )
            conn.commit()

    def run(
        self,
        worker_fn: Callable[[Path], dict[str, Any]],
        *,
        deduplicate: bool = True,
        progress_cb: ProgressCallback = None,
    ) -> dict[str, Any]:
        """Execute all pending/resumed items with concurrency, retries, deduplication & crash recovery."""
        t0 = time.monotonic()
        with self._connect() as conn:
            # Recover any items left 'running' from an earlier crash without charging the crashed attempt
            conn.execute("UPDATE batch_items SET status = 'pending', attempts = MAX(0, attempts - 1) WHERE status = 'running'")
            conn.commit()
            rows = conn.execute(
                "SELECT item_id, file_path, priority, file_sha256, status, attempts FROM batch_items ORDER BY priority DESC, item_id ASC"
            ).fetchall()

        total = len(rows)
        completed_by_sha: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            for sha_val, rjson in conn.execute("SELECT file_sha256, result_json FROM batch_items WHERE status = 'completed' AND file_sha256 != ''"):
                completed_by_sha[sha_val] = json.loads(rjson)

        to_process: list[tuple[str, str, str, int]] = []
        deferred_dups: list[tuple[str, str, str, int]] = []
        seen_pending_sha: set[str] = set(completed_by_sha.keys())
        done_count = 0
        for item_id, fp, _, sha, status, attempts in rows:
            if status in ("completed", "deduplicated"):
                done_count += 1
            elif deduplicate and sha and sha in seen_pending_sha:
                deferred_dups.append((item_id, fp, sha, attempts))
            else:
                if sha:
                    seen_pending_sha.add(sha)
                to_process.append((item_id, fp, sha, attempts))

        sha_lock = threading.Lock()
        done_lock = threading.Lock()

        def _process_one(rec: tuple[str, str, str, int]) -> None:
            nonlocal done_count
            item_id, fp, sha, prev_attempts = rec
            self._pause_event.wait()
            if self._cancel_event.is_set():
                self._update_item(item_id, status="cancelled", attempts=prev_attempts, error="Cancelled by user.")
                return

            attempts = prev_attempts
            last_err = ""
            while attempts <= self.max_retries:
                if self._cancel_event.is_set():
                    self._update_item(item_id, status="cancelled", attempts=attempts, error="Cancelled by user.")
                    return
                attempts += 1
                self._update_item(item_id, status="running", attempts=attempts)
                try:
                    res = worker_fn(Path(fp))
                    if sha:
                        with sha_lock:
                            completed_by_sha[sha] = res
                    self._update_item(item_id, status="completed", attempts=attempts, result=res)
                    with done_lock:
                        done_count += 1
                        emit_progress(progress_cb, done_count, max(1, total), f"Completed {Path(fp).name}")
                    return
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"

            self._update_item(item_id, status="failed", attempts=attempts, error=last_err)
            with done_lock:
                done_count += 1
                emit_progress(progress_cb, done_count, max(1, total), f"Failed {Path(fp).name}")

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futs = [pool.submit(_process_one, rec) for rec in to_process]
            for f in as_completed(futs):
                f.result()

        # Resolve deferred SHA-256 duplicates deterministically after primary items finish
        for item_id, fp, sha, prev_attempts in deferred_dups:
            if self._cancel_event.is_set():
                self._update_item(item_id, status="cancelled", attempts=prev_attempts, error="Cancelled by user.")
                continue
            cached = completed_by_sha.get(sha)
            if cached is not None:
                self._update_item(
                    item_id,
                    status="deduplicated",
                    attempts=prev_attempts,
                    result={"deduplicatedFromSha256": sha[:16], "cached": cached},
                )
                done_count += 1
                emit_progress(progress_cb, done_count, max(1, total), f"Deduplicated {Path(fp).name}")
            else:
                _process_one((item_id, fp, sha, prev_attempts))

        elapsed = max(0.001, time.monotonic() - t0)
        return self.summary(elapsed_s=elapsed)

    def summary(self, *, elapsed_s: float = 0.0) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT item_id, file_path, status, attempts, error, result_json FROM batch_items").fetchall()
        counts: dict[str, int] = {}
        items: list[dict[str, Any]] = []
        for item_id, fp, st, att, err, rj in rows:
            counts[st] = counts.get(st, 0) + 1
            items.append({
                "itemId": item_id,
                "fileName": Path(fp).name,
                "status": st,
                "attempts": att,
                "error": err,
                "result": json.loads(rj),
            })
        processed = counts.get("completed", 0) + counts.get("deduplicated", 0) + counts.get("failed", 0)
        rate = processed / elapsed_s if elapsed_s > 0 else 0.0
        remaining = counts.get("pending", 0) + counts.get("running", 0)
        eta_s = (remaining / rate) if rate > 0 else 0.0
        return {
            "total": len(rows),
            "counts": counts,
            "elapsedSeconds": round(elapsed_s, 3),
            "docsPerSecond": round(rate, 2),
            "etaSeconds": round(eta_s, 2),
            "items": items,
        }


def run_accounting_pipeline_recipe(
    pdf_paths: list[str | Path],
    output_dir: str | Path,
    *,
    checkpoint_db: str | Path | None = None,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Recipe 1: Enterprise Accounting Pipeline (analyze -> tables -> financial checks -> Excel -> exception inventory)."""
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    db = Path(checkpoint_db) if checkpoint_db else (out_root / "accounting_pipeline.db")
    runner = BatchQueueRunner(db, max_workers=max_workers, max_retries=1)
    runner.enqueue(pdf_paths)

    def _work(src: Path) -> dict[str, Any]:
        fin = analyze_financial_pdf(src)
        xlsx_out = out_root / "excel" / f"{src.stem}_{fin.file_sha256[:8]}.xlsx"
        rep = export_pdf_to_excel(src, xlsx_out, options=ExcelExportOptions(profile="editable_accounting", overwrite=True))
        return {
            "documentType": fin.classification.primary_type,
            "discrepancyCount": len(fin.discrepancies),
            "excelOutput": rep.output_path,
            "tableCount": rep.table_count,
        }

    summary = runner.run(_work, deduplicate=True)
    inv_path = out_root / "accounting_pipeline_summary.json"
    inv_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    summary["summaryJson"] = str(inv_path)
    return summary


def run_tax_organizer_recipe(
    packet_paths: list[str | Path],
    output_dir: str | Path,
    *,
    checkpoint_db: str | Path | None = None,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Recipe 2: Tax Organizer Pipeline (separate packets -> recognize 19 US tax forms -> PII-redacted inventory)."""
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    db = Path(checkpoint_db) if checkpoint_db else (out_root / "tax_organizer.db")
    runner = BatchQueueRunner(db, max_workers=max_workers, max_retries=1)
    runner.enqueue(packet_paths)

    def _work(src: Path) -> dict[str, Any]:
        sep = detect_document_boundaries(src)
        sess = SeparationReviewSession(sep)
        pkt_out = out_root / src.stem
        exp = sess.export_split_packets(pkt_out, organize_by_category=True)
        recognized: list[dict[str, Any]] = []
        for doc_entry in exp["documents"]:
            tres = recognize_tax_form_pdf(doc_entry["outputFile"])
            recognized.append({
                "file": Path(doc_entry["outputFile"]).name,
                "formType": tres.form_type,
                "taxYear": tres.tax_year,
                "boxCount": len(tres.boxes),
                "redactedSummary": tres.redacted_summary,
            })
        return {
            "groupCount": len(sep.groups),
            "outputDir": str(pkt_out),
            "recognizedForms": recognized,
        }

    summary = runner.run(_work, deduplicate=True)
    inv_path = out_root / "tax_organizer_summary.json"
    inv_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    summary["summaryJson"] = str(inv_path)
    return summary


# ---------------------------------------------------------------------------
# Milestone 39: Disk-space guards, transactional publishing & local schedules
# ---------------------------------------------------------------------------

import os
import shutil


def check_disk_space_preflight(target_dir: str | Path, *, min_free_mb: float = 100.0) -> dict[str, Any]:
    """Verify adequate local disk space before starting a large batch job."""
    p = Path(target_dir)
    probe = p if p.exists() else p.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage = shutil.disk_usage(str(probe))
    free_mb = usage.free / (1024 * 1024)
    ok = free_mb >= min_free_mb
    if not ok:
        from . import DocumentIntelligenceError
        raise DocumentIntelligenceError(
            "INSUFFICIENT_DISK_SPACE",
            f"Only {free_mb:.1f} MB free at '{probe}'; minimum {min_free_mb:.1f} MB required.",
        )
    return {
        "ok": True,
        "path": str(probe),
        "freeMb": round(free_mb, 2),
        "totalMb": round(usage.total / (1024 * 1024), 2),
        "minRequiredMb": min_free_mb,
    }


def transactional_publish_dir(staging_dir: str | Path, final_dir: str | Path, *, overwrite: bool = False) -> Path:
    """Atomically promote staged batch outputs into final_dir, cleaning up temp staging on failure."""
    stg = Path(staging_dir)
    dst = Path(final_dir)
    if not stg.exists() or not stg.is_dir():
        from . import DocumentIntelligenceError
        raise DocumentIntelligenceError("STAGING_MISSING", f"Staging directory missing: {stg}")
    if dst.exists() and not overwrite:
        from . import DocumentIntelligenceError
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Destination directory already exists: {dst.name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    try:
        if dst.exists():
            backup = dst.parent / f".{dst.name}.bak_{int(time.time() * 1000)}"
            os.replace(str(dst), str(backup))
        os.replace(str(stg), str(dst))
        if backup and backup.exists():
            shutil.rmtree(str(backup), ignore_errors=True)
        return dst
    except Exception:
        if backup and backup.exists() and not dst.exists():
            os.replace(str(backup), str(dst))
        raise


@dataclass
class LocalBatchScheduleConfig:
    """Local-only scheduled batch processing configuration (explicitly disabled by default)."""

    schedule_id: str
    pipeline_name: str
    watch_folder: str
    output_folder: str
    interval_minutes: int = 60
    enabled: bool = False  # Disabled by default; never runs unattended without opt-in!
    require_approval_before_write: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "scheduleId": self.schedule_id,
            "pipelineName": self.pipeline_name,
            "watchFolder": self.watch_folder,
            "outputFolder": self.output_folder,
            "intervalMinutes": self.interval_minutes,
            "enabled": self.enabled,
            "requireApprovalBeforeWrite": self.require_approval_before_write,
        }
