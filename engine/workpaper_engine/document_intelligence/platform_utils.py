"""Cross-platform utilities for macOS, Windows, and Linux (DI-007 & DI-014).

Eliminates Linux-only assumptions:
- `peak_rss_mb`: handles macOS `ru_maxrss` in bytes vs Linux `ru_maxrss` in KiB,
  with Windows `GetProcessMemoryInfo` fallback and optional child-process RSS.
- `find_libreoffice_exe`: discovers `soffice` on PATH, macOS `.app` bundle, and
  Windows Program Files installations.
- `canonical_path`: resolves symlinks including macOS `/var` -> `/private/var`.
- `verify_sha256sums_file`: pure-Python SHA256SUMS verifier avoiding Linux-only
  `sha256sum` CLI assumptions.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path


def ru_maxrss_to_mb(raw_ru_maxrss: int | float, platform_name: str | None = None) -> float:
    """Convert POSIX `getrusage().ru_maxrss` to MiB accurately across platforms (DI-014).

    - macOS (`darwin`): `ru_maxrss` is reported in **bytes** -> divide by `1024 * 1024`.
    - Linux / other POSIX: `ru_maxrss` is reported in **KiB** -> divide by `1024`.
    """
    plat = (platform_name or sys.platform).lower()
    if plat == "darwin":
        return round(float(raw_ru_maxrss) / (1024.0 * 1024.0), 2)
    return round(float(raw_ru_maxrss) / 1024.0, 2)


def _windows_peak_working_set_bytes() -> int:
    """Return this process's PeakWorkingSetSize in bytes via psapi.GetProcessMemoryInfo.

    Raises OSError when Windows cannot report the value. Never returns a placeholder.
    """
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    # Private WinDLL instances so these prototypes do not alter the shared
    # ctypes.windll objects used elsewhere in the engine.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    if counters.PeakWorkingSetSize <= 0:
        raise OSError("GetProcessMemoryInfo reported no peak working set.")
    return int(counters.PeakWorkingSetSize)


def measured_peak_rss_mb() -> float:
    """Return this process's peak resident memory in MiB, or raise if it cannot be measured.

    - Windows: PeakWorkingSetSize (bytes) from GetProcessMemoryInfo.
    - macOS / Linux: `getrusage(RUSAGE_SELF).ru_maxrss` with platform units (DI-014).

    Unlike `peak_rss_mb`, this never substitutes 0.0 for a failed reading, so
    callers that assert a memory budget cannot pass on a missing metric.
    """
    if sys.platform == "win32":
        return round(_windows_peak_working_set_bytes() / (1024.0 * 1024.0), 2)
    import resource

    return ru_maxrss_to_mb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)


def peak_rss_mb(*, include_children: bool = False) -> float:
    """Return peak resident set size in MiB on macOS, Linux, and Windows."""
    if sys.platform == "win32":
        try:
            return round(_windows_peak_working_set_bytes() / (1024.0 * 1024.0), 2)
        except Exception:
            return 0.0

    import resource

    self_mb = ru_maxrss_to_mb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)
    if not include_children:
        return self_mb
    child_mb = ru_maxrss_to_mb(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, sys.platform)
    return round(self_mb + child_mb, 2)


def find_libreoffice_exe() -> str | None:
    """Locate LibreOffice `soffice` across Linux, macOS, and Windows (DI-007)."""
    env_override = os.environ.get("WPT_LIBREOFFICE") or os.environ.get("LEDGERPDF_SOFFICE")
    if env_override and Path(env_override).is_file():
        return str(Path(env_override))
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[Path] = [
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
        Path("/usr/local/bin/soffice"),
        Path("/opt/homebrew/bin/soffice"),
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def canonical_path(path: str | Path) -> Path:
    """Resolve symlinks including macOS `/var` -> `/private/var` consistently."""
    return Path(os.path.realpath(str(path)))


def verify_sha256sums_file(sums_path: str | Path) -> tuple[int, list[str]]:
    """Pure-Python SHA256SUMS.txt verifier compatible with Linux, macOS, and Windows (DI-007)."""
    sp = Path(sums_path)
    base_dir = sp.parent
    checked = 0
    mismatches: list[str] = []
    for raw_line in sp.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            parts = line.split(None, 1)
        if len(parts) != 2:
            mismatches.append(f"MALFORMED: {line}")
            continue
        expected_hex, rel_path = parts[0].strip().lower(), parts[1].strip().lstrip("*")
        target = base_dir / rel_path
        if not target.is_file():
            mismatches.append(f"MISSING: {rel_path}")
            continue
        actual_hex = hashlib.sha256(target.read_bytes()).hexdigest().lower()
        checked += 1
        if actual_hex != expected_hex:
            mismatches.append(f"MISMATCH: {rel_path} (expected {expected_hex[:12]}, got {actual_hex[:12]})")
    return checked, mismatches
