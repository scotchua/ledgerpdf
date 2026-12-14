"""LedgerPDF Document Intelligence Platform — fully local, AGPL-free core engine.

Provides versioned intermediate document representation, local OCR, layout
reconstruction, multi-strategy table extraction, exact Decimal financial
intelligence, editable Office exports, reverse PDF conversion, accounting
templates, US tax document recognition, intelligent document separation,
evidence-linked workpaper adapters, 32 typed MCP agent tool contracts, and
resumable batch automation.
"""

from __future__ import annotations

import threading
from typing import Callable

IR_SCHEMA_VERSION = "1.0.0"


class DocumentIntelligenceError(ValueError):
    """Typed, path-safe error for all Document Intelligence operations."""

    def __init__(self, code: str, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class CancelledError(RuntimeError):
    """Raised cleanly when a long-running operation is cancelled."""

    code = "CANCELLED"


CancelToken = threading.Event | Callable[[], bool] | None
ProgressCallback = Callable[[int, int, str], None] | None


def check_cancelled(cancel: CancelToken, phase: str = "processing") -> None:
    if cancel is None:
        return
    if isinstance(cancel, threading.Event):
        if cancel.is_set():
            raise CancelledError(f"Operation cancelled during {phase}.")
    elif callable(cancel) and cancel():
        raise CancelledError(f"Operation cancelled during {phase}.")


def emit_progress(cb: ProgressCallback, done: int, total: int, phase: str) -> None:
    if cb is not None:
        cb(done, total, phase)


PDFIUM_LOCK = threading.RLock()


__all__ = [
    "IR_SCHEMA_VERSION",
    "PDFIUM_LOCK",
    "DocumentIntelligenceError",
    "CancelledError",
    "CancelToken",
    "ProgressCallback",
    "check_cancelled",
    "emit_progress",
]
