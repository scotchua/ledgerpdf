"""Milestone 97: Bounded-Concurrency Scheduler with Strict Native-vs-OCR Lane Separation.

Prevents CPU- and memory-heavy scanned OCR jobs from starving interactive
native-text PDF analysis, table recognition, and Excel export operations.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import os
from .platform_utils import peak_rss_mb
import threading
import time
from typing import Any, Callable, TypeVar

from . import CancelToken, DocumentIntelligenceError, check_cancelled

T = TypeVar("T")


def current_rss_mb() -> float:
    """Return current process RSS in MiB (Linux /proc/self/status or ru_maxrss fallback)."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 2)
    except OSError:
        pass
    return peak_rss_mb()


@dataclass(frozen=True)
class SchedulerLimits:
    max_native_workers: int = 4
    max_ocr_workers: int = 2
    max_memory_mb: float = 2048.0
    ocr_queue_limit: int = 64


class DocumentIntelligenceScheduler:
    """Dual-lane bounded-concurrency executor separating fast native PDF work from heavy OCR."""

    def __init__(self, limits: SchedulerLimits | None = None) -> None:
        cpu_cnt = os.cpu_count() or 2
        default_limits = SchedulerLimits(
            max_native_workers=max(2, min(4, cpu_cnt * 2)),
            max_ocr_workers=max(1, min(2, cpu_cnt)),
        )
        self.limits = limits or default_limits
        self._native_pool = ThreadPoolExecutor(
            max_workers=self.limits.max_native_workers,
            thread_name_prefix="di-native",
        )
        self._ocr_pool = ThreadPoolExecutor(
            max_workers=self.limits.max_ocr_workers,
            thread_name_prefix="di-ocr",
        )
        self._ocr_sem = threading.BoundedSemaphore(self.limits.ocr_queue_limit)
        self._stats_lock = threading.Lock()
        self._native_submitted = 0
        self._ocr_submitted = 0
        self._closed = False

    def submit_native(
        self,
        fn: Callable[..., T],
        *args: Any,
        cancel: CancelToken = None,
        **kwargs: Any,
    ) -> Future[T]:
        if self._closed:
            raise DocumentIntelligenceError("SCHEDULER_CLOSED", "DocumentIntelligenceScheduler is closed.")

        def _wrapped() -> T:
            check_cancelled(cancel, phase="native_lane_start")
            return fn(*args, **kwargs)

        with self._stats_lock:
            self._native_submitted += 1
        return self._native_pool.submit(_wrapped)

    def submit_ocr(
        self,
        fn: Callable[..., T],
        *args: Any,
        cancel: CancelToken = None,
        **kwargs: Any,
    ) -> Future[T]:
        if self._closed:
            raise DocumentIntelligenceError("SCHEDULER_CLOSED", "DocumentIntelligenceScheduler is closed.")
        if not self._ocr_sem.acquire(blocking=False):
            raise DocumentIntelligenceError(
                "OCR_QUEUE_FULL",
                f"OCR queue reached bounded limit ({self.limits.ocr_queue_limit}). Wait for active jobs to finish.",
            )

        def _wrapped() -> T:
            try:
                check_cancelled(cancel, phase="ocr_lane_start")
                rss = current_rss_mb()
                if rss > self.limits.max_memory_mb:
                    raise DocumentIntelligenceError(
                        "MEMORY_CEILING_EXCEEDED",
                        f"Process RSS ({rss:.1f} MiB) exceeded configured ceiling ({self.limits.max_memory_mb:.1f} MiB).",
                    )
                return fn(*args, **kwargs)
            finally:
                self._ocr_sem.release()

        with self._stats_lock:
            self._ocr_submitted += 1
        return self._ocr_pool.submit(_wrapped)

    def metrics(self) -> dict[str, Any]:
        with self._stats_lock:
            return {
                "maxNativeWorkers": self.limits.max_native_workers,
                "maxOcrWorkers": self.limits.max_ocr_workers,
                "maxMemoryMb": self.limits.max_memory_mb,
                "nativeSubmitted": self._native_submitted,
                "ocrSubmitted": self._ocr_submitted,
                "currentRssMb": current_rss_mb(),
            }

    def shutdown(self, *, wait: bool = True) -> None:
        self._closed = True
        self._native_pool.shutdown(wait=wait)
        self._ocr_pool.shutdown(wait=wait)

    def __enter__(self) -> DocumentIntelligenceScheduler:
        return self

    def __exit__(self, *_: Any) -> None:
        self.shutdown(wait=True)
