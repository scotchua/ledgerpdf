"""Milestone 2 — Advanced Local OCR Platform with Pluggable Backends, QA, and Searchable PDF Creation.

Nonnegotiable rules inherited from LedgerPDF:
- OCR is an estimate, never presented as native digital text (`provenance="ocr"`).
- Trustworthy native digital text is preserved by default unless caller explicitly
  requests replacement in a separate copy.
- Original PDFs are NEVER modified; searchable PDFs are written exclusively to a
  new collision-safe output path with invisible render-mode-3 text preserving
  original page appearance.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

if os.environ.get("LEDGERPDF_NO_OPENCV", "").strip().lower() in ("1", "true", "yes"):
    cv2 = None  # type: ignore[assignment]
else:
    try:
        import cv2
    except ImportError:
        cv2 = None  # type: ignore[assignment]
import numpy as np
from PIL import Image
import pypdf
from pypdf.generic import NameObject
import pypdfium2 as pdfium
from reportlab.pdfgen import canvas as rl_canvas

from .. import bundled_tesseract, ocr_careful
from ..geometry import PageGeom, visual_to_user
from ..pdf_snapshot import read_pdf_snapshot
from . import (
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .analyzer import AnalysisOptions, analyze_pdf
from .ir import BBox, SourceRef
from .preprocess import (
    PreprocessOptions,
    PreprocessResult,
    generate_preprocess_candidates,
    preprocess_for_ocr,
)

OCR_DPI = 300
MAX_OCR_PIXELS = 4000
SUSPICIOUS_CONF_FLOOR = 72.0
REPROCESS_CONF_FLOOR = 65.0

_CONFUSABLE_NUMERIC_RE = re.compile(r"(?=.*\d)(?=.*[OoIlSB])[$€£()0-9.,\-OoIlSB]{3,}")


@dataclass(frozen=True)
class OcrWord:
    word_id: str
    text: str
    box: BBox  # Normalized [0, 1] on original displayed page
    confidence: float  # 0.0..100.0
    line_num: int
    block_num: int
    engine: str
    language: str
    reprocessed: bool = False
    suspicious: bool = False
    suspicious_reasons: tuple[str, ...] = ()
    source_ref: SourceRef | None = None


@dataclass(frozen=True)
class OcrLine:
    line_id: str
    text: str
    box: BBox
    confidence: float
    words: tuple[OcrWord, ...]


@dataclass(frozen=True)
class UnrecognizedRegion:
    region_id: str
    box: BBox
    ink_ratio: float
    reason: str


@dataclass
class OcrPageResult:
    page_index: int
    page_number: int
    skipped_native_text: bool
    had_existing_ocr_layer: bool
    engine: str
    languages: str
    detected_script: str
    orientation_deg: int
    page_confidence: float
    words: list[OcrWord]
    lines: list[OcrLine]
    suspicious_words: list[OcrWord]
    unrecognized_regions: list[UnrecognizedRegion]
    preprocess_steps: list[str]
    warnings: list[str] = field(default_factory=list)
    requested_backend: str = "auto"
    attempted_backends: list[str] = field(default_factory=list)
    selected_backend: str = ""
    retry_reason: str | None = None
    alternative_results: list[dict[str, Any]] = field(default_factory=list)
    backend_conflicts: list[dict[str, Any]] = field(default_factory=list)
    financial_consensus: list[dict[str, Any]] = field(default_factory=list)
    arbitration_diagnostics: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pageIndex": self.page_index,
            "pageNumber": self.page_number,
            "skippedNativeText": self.skipped_native_text,
            "hadExistingOcrLayer": self.had_existing_ocr_layer,
            "engine": self.engine,
            "requestedBackend": self.requested_backend,
            "attemptedBackends": list(self.attempted_backends),
            "selectedBackend": self.selected_backend or self.engine,
            "retryReason": self.retry_reason,
            "alternativeResults": list(self.alternative_results),
            "backendConflicts": list(self.backend_conflicts),
            "financialConsensus": list(self.financial_consensus),
            "arbitrationDiagnostics": dict(self.arbitration_diagnostics),
            "languages": self.languages,
            "detectedScript": self.detected_script,
            "orientationDeg": self.orientation_deg,
            "pageConfidence": round(self.page_confidence, 2),
            "averageConfidence": round(self.page_confidence, 2),
            "wordCount": len(self.words),
            "suspiciousCount": len(self.suspicious_words),
            "suspiciousWordCount": len(self.suspicious_words),
            "unrecognizedRegionCount": len(self.unrecognized_regions),
            "preprocessSteps": list(self.preprocess_steps),
            "warnings": list(self.warnings),
            "text": self.text,
            "words": [
                {
                    "wordId": w.word_id,
                    "text": w.text,
                    "box": w.box.to_list(),
                    "confidence": w.confidence,
                    "suspicious": w.suspicious,
                    "suspiciousReasons": list(w.suspicious_reasons),
                    "reprocessed": w.reprocessed,
                    "sourceRef": w.source_ref.to_dict() if w.source_ref else None,
                }
                for w in self.words
            ],
            "unrecognizedRegions": [
                {"regionId": r.region_id, "box": r.box.to_list(), "inkRatio": r.ink_ratio, "reason": r.reason}
                for r in self.unrecognized_regions
            ],
        }


@dataclass(frozen=True)
class OcrOptions:
    languages: str = "eng"
    auto_detect_language: bool = True
    psm: int = 6
    page_indices: tuple[int, ...] | None = None
    region: BBox | None = None  # Selected-region OCR on normalized [0,1] coords
    preserve_native_text: bool = True
    replace_existing_ocr: bool = False
    reprocess_low_confidence: bool = True
    preprocess: PreprocessOptions = field(default_factory=PreprocessOptions)
    backend: str = "auto"  # "auto" | "tesseract" | "macos-vision" | "onnxruntime" | "windows-ocr"
    backend_by_page: dict[int, str] | None = None
    onnx_model_path: str | None = None
    onnx_charset_path: str | None = None
    dot_matrix_mode: bool = False


@dataclass(frozen=True)
class OcrCorrectionEntry:
    correction_id: str
    timestamp_utc: str
    page_index: int
    word_id: str
    original_text: str
    corrected_text: str
    reviewer: str
    reason: str
    source_ref: SourceRef | None


class OcrCorrectionHistory:
    """Reversible human OCR correction workflow with undo, redo, and full audit trail."""

    def __init__(self) -> None:
        self._applied: list[OcrCorrectionEntry] = []
        self._undone: list[OcrCorrectionEntry] = []
        self._log: list[dict[str, Any]] = []

    def apply(
        self,
        page_result: OcrPageResult,
        word_id: str,
        new_text: str,
        *,
        reviewer: str = "reviewer",
        reason: str = "",
    ) -> OcrCorrectionEntry:
        idx = next((i for i, w in enumerate(page_result.words) if w.word_id == word_id), -1)
        if idx < 0:
            raise DocumentIntelligenceError("WORD_NOT_FOUND", f"OCR word {word_id} not found on page {page_result.page_number}.")
        old_w = page_result.words[idx]
        entry = OcrCorrectionEntry(
            correction_id=f"corr_{len(self._log) + 1:04d}",
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            page_index=page_result.page_index,
            word_id=word_id,
            original_text=old_w.text,
            corrected_text=new_text,
            reviewer=reviewer,
            reason=reason,
            source_ref=old_w.source_ref,
        )
        page_result.words[idx] = OcrWord(
            word_id=old_w.word_id,
            text=new_text,
            box=old_w.box,
            confidence=old_w.confidence,
            line_num=old_w.line_num,
            block_num=old_w.block_num,
            engine=f"{old_w.engine}+human_corrected",
            language=old_w.language,
            reprocessed=old_w.reprocessed,
            suspicious=False,
            suspicious_reasons=(),
            source_ref=old_w.source_ref,
        )
        page_result.lines = _rebuild_lines(page_result.words, page_result.page_index)
        page_result.suspicious_words = [w for w in page_result.words if w.suspicious]
        self._applied.append(entry)
        self._undone.clear()
        self._log.append({"action": "apply", **asdict(entry)})
        return entry

    def undo(self, page_result: OcrPageResult) -> bool:
        if not self._applied:
            return False
        entry = self._applied.pop()
        for i, w in enumerate(page_result.words):
            if w.word_id == entry.word_id and page_result.page_index == entry.page_index:
                page_result.words[i] = OcrWord(
                    word_id=w.word_id,
                    text=entry.original_text,
                    box=w.box,
                    confidence=w.confidence,
                    line_num=w.line_num,
                    block_num=w.block_num,
                    engine=w.engine.replace("+human_corrected", ""),
                    language=w.language,
                    reprocessed=w.reprocessed,
                    suspicious=w.confidence < SUSPICIOUS_CONF_FLOOR,
                    suspicious_reasons=("Reverted to original OCR estimate",) if w.confidence < SUSPICIOUS_CONF_FLOOR else (),
                    source_ref=w.source_ref,
                )
                break
        page_result.lines = _rebuild_lines(page_result.words, page_result.page_index)
        page_result.suspicious_words = [w for w in page_result.words if w.suspicious]
        self._undone.append(entry)
        self._log.append({"action": "undo", "correction_id": entry.correction_id})
        return True

    def redo(self, page_result: OcrPageResult) -> bool:
        if not self._undone:
            return False
        entry = self._undone.pop()
        for i, w in enumerate(page_result.words):
            if w.word_id == entry.word_id and page_result.page_index == entry.page_index:
                page_result.words[i] = OcrWord(
                    word_id=w.word_id,
                    text=entry.corrected_text,
                    box=w.box,
                    confidence=w.confidence,
                    line_num=w.line_num,
                    block_num=w.block_num,
                    engine=f"{w.engine}+human_corrected",
                    language=w.language,
                    reprocessed=w.reprocessed,
                    suspicious=False,
                    suspicious_reasons=(),
                    source_ref=w.source_ref,
                )
                break
        page_result.lines = _rebuild_lines(page_result.words, page_result.page_index)
        page_result.suspicious_words = [w for w in page_result.words if w.suspicious]
        self._applied.append(entry)
        self._log.append({"action": "redo", "correction_id": entry.correction_id})
        return True

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._log)


def _windows_ocr_available() -> bool:
    if os.name != "nt":
        return False
    try:
        import winsdk.windows.media.ocr  # type: ignore[import-not-found]  # noqa: F401
        return True
    except Exception:
        return False


def _macos_vision_available() -> bool:
    try:
        from .. import ocr_vision
        return bool(ocr_vision.available())
    except Exception:
        return False


def _resolve_onnx_model(explicit_path: str | None = None) -> Path | None:
    cand = explicit_path or os.environ.get("LEDGERPDF_ONNX_OCR_MODEL")
    if cand:
        p = Path(cand)
        if p.exists() and p.is_file():
            return p
    return None


def _find_tesseract_exe() -> str | None:
    """Locate local Tesseract executable across Linux, macOS (Homebrew/MacPorts), and Windows."""
    return bundled_tesseract.find(_installed_tesseract_exe)


def _installed_tesseract_exe() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for cand in (
        "/opt/homebrew/bin/tesseract",
        "/usr/local/bin/tesseract",
        "/opt/local/bin/tesseract",
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ):
        if Path(cand).is_file():
            return cand
    return None


def available_ocr_backends(*, onnx_model_path: str | None = None) -> list[dict[str, Any]]:
    """Inspect and honestly report installed local OCR engines, readiness, licenses, and capabilities."""
    backends: list[dict[str, Any]] = []
    tess = _find_tesseract_exe()
    tess_langs: list[str] = []
    if tess:
        ours = {}
        if bundled_tesseract.ours_only():
            ours = {
                # The first line names the data folder in UTF-8, whatever the PC's own encoding is.
                "encoding": "utf-8",
                "errors": "replace",
                # Tesseract looks at this folder even when told another one, and it can be on a drive that no longer answers.
                "env": {key: value for key, value in os.environ.items() if key.upper() != "TESSDATA_PREFIX"},
            }
        r = subprocess.run(
            [tess, *bundled_tesseract.data_args(), "--list-langs"], capture_output=True, text=True, timeout=10, **ours
        )
        if r.returncode == 0:
            tess_langs = [ln.strip() for ln in r.stdout.splitlines()[1:] if ln.strip()]
    backends.append(
        {
            "name": "tesseract",
            "available": bool(tess),
            "license": "Apache-2.0",
            "perWordConfidence": True,
            "languages": tess_langs,
            "osdSupported": "osd" in tess_langs,
            "portable": ["macOS", "Windows", "Linux"],
            **({"note": f"{bundled_tesseract.DAMAGED}."} if not tess and bundled_tesseract.ours_only() else {}),
        }
    )

    ort_installed = False
    ort_version = None
    try:
        import onnxruntime as ort
        ort_installed = True
        ort_version = ort.__version__
    except ImportError:
        pass
    model_file = _resolve_onnx_model(onnx_model_path)
    backends.append(
        {
            "name": "onnxruntime",
            "available": bool(ort_installed and model_file is not None),
            "runtimeInstalled": ort_installed,
            "modelReady": model_file is not None,
            "modelPath": str(model_file) if model_file else None,
            "version": ort_version,
            "license": "MIT",
            "perWordConfidence": True,
            "note": (
                "Ready with local ONNX OCR model."
                if (ort_installed and model_file)
                else "ONNX Runtime installed, but no local .onnx OCR model file is configured; will NOT silently fall back to Tesseract."
                if ort_installed
                else "onnxruntime not installed."
            ),
            "portable": ["macOS", "Windows", "Linux", "iPadOS (CoreML EP)"],
        }
    )

    vision_ok = _macos_vision_available()
    backends.append(
        {
            "name": "macos-vision",
            "available": vision_ok,
            "license": "Apple System Framework (no bundled binary)",
            "perWordConfidence": True,
            "note": "Available via native Apple Vision framework." if vision_ok else "Requires macOS (Darwin) with PyObjC Vision/Quartz.",
            "portable": ["macOS", "iPadOS"],
        }
    )

    win_ok = _windows_ocr_available()
    backends.append(
        {
            "name": "windows-ocr",
            "available": win_ok,
            "license": "Windows System WinRT API (no bundled binary)",
            "perWordConfidence": False,
            "note": "Available via Windows.Media.Ocr." if win_ok else "Requires Windows with WinRT OCR runtime.",
            "portable": ["Windows"],
        }
    )
    return backends


def normalize_ocr_confidence(raw_conf: float, *, scale: str = "0_100") -> float:
    """Normalize any engine confidence to [0.0, 100.0]."""
    val = float(raw_conf)
    if scale == "0_1":
        val *= 100.0
    return round(max(0.0, min(100.0, val)), 2)


def candidate_ocr_backends(requested: str, *, onnx_model_path: str | None = None) -> list[str]:
    """Return ordered local backends to attempt.

    - Explicit backend request: returns ONLY that backend (or raises OCR_BACKEND_UNAVAILABLE).
    - Auto request: returns ALL available local backends in preference order so automatic
      quality recovery (DI-005) can retry if the primary backend yields empty/unusable output.
    """
    req = (requested or "auto").strip().lower()
    inv = {b["name"]: b for b in available_ocr_backends(onnx_model_path=onnx_model_path)}

    if req == "auto":
        avail = [pref for pref in ("macos-vision", "tesseract", "onnxruntime", "windows-ocr") if inv.get(pref, {}).get("available")]
        if not avail:
            raise DocumentIntelligenceError(
                "NO_OCR_BACKEND",
                "No local OCR backend is available on this machine (checked macos-vision, tesseract, onnxruntime, windows-ocr)."
                + (f" {bundled_tesseract.DAMAGED}." if bundled_tesseract.ours_only() else ""),
            )
        return avail

    if req not in inv:
        raise DocumentIntelligenceError(
            "UNKNOWN_OCR_BACKEND",
            f"Unknown OCR backend '{requested}'. Supported: auto, tesseract, onnxruntime, macos-vision, windows-ocr.",
        )

    if not inv[req]["available"]:
        reason = inv[req].get("note") or f"OCR backend '{req}' is not available on this host."
        raise DocumentIntelligenceError(
            "OCR_BACKEND_UNAVAILABLE",
            f"Requested OCR backend '{req}' is unavailable: {reason} Refusing silent fallback.",
            details={"requestedBackend": req, "availableBackends": [k for k, v in inv.items() if v["available"]]},
        )
    return [req]


def resolve_ocr_backend(requested: str, *, onnx_model_path: str | None = None) -> str:
    """Resolve primary requested OCR backend strictly — NEVER silently substitute an explicit unavailable engine."""
    return candidate_ocr_backends(requested, onnx_model_path=onnx_model_path)[0]


def _run_onnx_ocr_words(
    img: Image.Image,
    model_path: Path,
    charset_path: str | None = None,
) -> list[dict[str, Any]]:
    """Execute a genuine local ONNX Runtime InferenceSession for OCR line recognition."""
    import onnxruntime as ort

    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    shape = inp.shape
    h_in = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) and shape[2] > 0 else 32
    w_in = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) and shape[3] > 0 else 128
    c_in = int(shape[1]) if len(shape) >= 4 and isinstance(shape[1], int) and shape[1] > 0 else 1

    gray = img.convert("L")
    arr_bin = np.asarray(gray, dtype=np.uint8)
    ink_rows = np.mean(arr_bin < 200, axis=1) > 0.005
    bands: list[tuple[int, int]] = []
    in_b, b_start = False, 0
    for r_i, has_ink in enumerate(ink_rows):
        if has_ink and not in_b:
            b_start, in_b = r_i, True
        elif not has_ink and in_b:
            if r_i - b_start >= 6:
                bands.append((max(0, b_start - 2), min(arr_bin.shape[0], r_i + 2)))
            in_b = False
    if in_b and arr_bin.shape[0] - b_start >= 6:
        bands.append((max(0, b_start - 2), arr_bin.shape[0]))
    if not bands:
        bands = [(0, arr_bin.shape[0])]

    charset = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz$.,-()/"
    if charset_path and Path(charset_path).exists():
        charset = Path(charset_path).read_text(encoding="utf-8").strip("\n")

    words: list[dict[str, Any]] = []
    im_h, im_w = arr_bin.shape[:2]
    for line_idx, (y0, y1) in enumerate(bands, start=1):
        crop = gray.crop((0, y0, im_w, y1)).resize((w_in, h_in), Image.Resampling.BILINEAR)
        t_arr = np.asarray(crop, dtype=np.float32) / 255.0
        tensor = np.stack([t_arr, t_arr, t_arr], axis=0)[None, :, :, :] if c_in == 3 else t_arr[None, None, :, :]
        outputs = sess.run(None, {inp.name: tensor})
        logits = np.asarray(outputs[0], dtype=np.float32)
        if logits.ndim == 3:
            logits = logits[0]
        if logits.ndim == 2 and logits.shape[0] > 0:
            probs = np.exp(logits - np.max(logits, axis=-1, keepdims=True))
            probs = probs / np.maximum(1e-9, np.sum(probs, axis=-1, keepdims=True))
            idxs = np.argmax(probs, axis=-1)
            confs = np.max(probs, axis=-1)
            decoded: list[str] = []
            prev_c = -1
            for ci in idxs:
                ci_int = int(ci)
                if ci_int != prev_c and 0 < ci_int <= len(charset):
                    decoded.append(charset[ci_int - 1])
                prev_c = ci_int
            text = "".join(decoded).strip()
            if text:
                words.append({
                    "text": text,
                    "conf": normalize_ocr_confidence(float(np.mean(confs)) * 100.0, scale="0_100"),
                    "box": [0.02, y0 / max(1, im_h), 0.98, y1 / max(1, im_h)],
                    "line_num": line_idx,
                    "block_num": 1,
                })
    return words


def _tesseract_env(work_dir: str) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": work_dir, "OMP_THREAD_LIMIT": "1"}
    if os.environ.get("TESSDATA_PREFIX") and not bundled_tesseract.ours_only():
        env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
    return env


def _tesseract_osd(exe: str, png_path: str) -> tuple[int, str, float]:
    """Run Tesseract Orientation & Script Detection (--psm 0) returning (rot_deg, script, confidence)."""
    try:
        r = subprocess.run(
            [exe, *bundled_tesseract.data_args(), png_path, "stdout", "--psm", "0"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=_tesseract_env(os.path.dirname(png_path)),
        )
        out = r.stdout + "\n" + r.stderr
        m_rot = re.search(r"Rotate:\s*(\d+)", out)
        m_scr = re.search(r"Script:\s*([A-Za-z]+)", out)
        m_conf = re.search(r"Orientation confidence:\s*([0-9.]+)", out)
        rot = int(m_rot.group(1)) % 360 if m_rot else 0
        scr = m_scr.group(1) if m_scr else "Latin"
        conf = float(m_conf.group(1)) if m_conf else 0.0
        return rot, scr, conf
    except Exception:
        return 0, "Latin", 0.0


def _run_tesseract_tsv(
    exe: str,
    img: Image.Image,
    *,
    lang: str,
    psm: int,
    extra_args: list[str] | None = None,
    timeout_s: int = 30,
) -> list[dict[str, Any]]:
    w, h = img.size
    with tempfile.TemporaryDirectory(prefix="ledgerpdf-ocr-") as tmp:
        png = os.path.join(tmp, "page.png")
        img.save(png, format="PNG")
        cmd = [exe, *bundled_tesseract.data_args(), png, "stdout", "-l", lang, "--psm", str(psm)]
        if extra_args:
            cmd.extend(extra_args)
        cmd.append("tsv")
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                env=_tesseract_env(tmp),
            )
        except subprocess.TimeoutExpired:
            return []
        if r.returncode != 0:
            raise DocumentIntelligenceError("OCR_FAILED", f"Tesseract failed: {(r.stderr or '').strip()[:160]}")
        out: list[dict[str, Any]] = []
        # QUOTE_NONE: a '"' read off the page is text, not the start of a quoted field.
        for row in csv.DictReader(r.stdout.split("\n"), delimiter="\t", quoting=csv.QUOTE_NONE):
            txt = (row.get("text") or "").strip()
            if not txt:
                continue
            try:
                conf = float(row.get("conf", "-1"))
                left, top = float(row["left"]), float(row["top"])
                bw, bh = float(row["width"]), float(row["height"])
                lnum = int(row.get("line_num", 0))
                bnum = int(row.get("block_num", 0))
            except (ValueError, KeyError, TypeError):
                continue
            if conf < 0 or bw <= 0 or bh <= 0:
                continue
            out.append(
                {
                    "text": txt,
                    "conf": round(conf, 2),
                    "box": (left / w, top / h, (left + bw) / w, (top + bh) / h),
                    "line_num": lnum,
                    "block_num": bnum,
                }
            )
        return out


def _flag_suspicious(text: str, conf: float) -> tuple[bool, tuple[str, ...]]:
    reasons: list[str] = []
    if conf < SUSPICIOUS_CONF_FLOOR:
        reasons.append(f"Low word confidence ({conf:.1f})")
    if _CONFUSABLE_NUMERIC_RE.search(text):
        reasons.append("Mixed digits and visually confusable letters (0/O, 1/l/I, 5/S, 8/B)")
    if any(ch in text for ch in ("|", "~", "`", "^")) and any(ch.isdigit() for ch in text):
        reasons.append("Unexpected noise glyph adjacent to digits")
    return bool(reasons), tuple(reasons)


def _detect_unrecognized_regions(gray_img: Image.Image, words: list[OcrWord], prep: PreprocessResult) -> list[UnrecognizedRegion]:
    """Detect substantial ink regions with zero recognized OCR words."""
    if cv2 is None:
        return []
    arr = np.asarray(gray_img.convert("L"), dtype=np.uint8)
    h, w = arr.shape
    _, bw = cv2.threshold(arr, 210, 255, cv2.THRESH_BINARY_INV)
    # Dilate slightly to merge characters into text-region blobs
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(12, w // 60), max(6, h // 120)))
    dilated = cv2.dilate(bw, kernel, iterations=1)
    num_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(dilated)
    out: list[UnrecognizedRegion] = []
    for lbl in range(1, num_labels):
        x, y, cw, ch, area = stats[lbl]
        if cw < w * 0.04 or ch < h * 0.012 or area < 180:
            continue
        norm_box = BBox(*prep.map_box_to_original((x / w, y / h, (x + cw) / w, (y + ch) / h)))
        # Check if any OCR word overlaps this ink cluster
        covered = any(norm_box.intersects(wd.box, pad=0.008) for wd in words)
        if not covered:
            ink_ratio = float(np.mean(bw[y : y + ch, x : x + cw] > 0))
            if 0.04 <= ink_ratio <= 0.85:
                out.append(
                    UnrecognizedRegion(
                        region_id=f"unrec_{len(out)}",
                        box=norm_box,
                        ink_ratio=round(ink_ratio, 4),
                        reason="Visible ink cluster produced no recognized OCR words",
                    )
                )
                if len(out) >= 24:
                    break
    return out


def _rebuild_lines(words: list[OcrWord], page_index: int) -> list[OcrLine]:
    if not words:
        return []
    from .financial_reconstructor import reading_order_line_groups

    # Same grouping that orders page words, so `page.words` and `page.text` always agree.
    index_groups = reading_order_line_groups([(w.box.x0, w.box.y0, w.box.x1, w.box.y1) for w in words])
    grouped: list[list[OcrWord]] = [[words[i] for i in grp] for grp in index_groups]
    lines: list[OcrLine] = []
    for idx, grp in enumerate(grouped):
        b = grp[0].box
        for item in grp[1:]:
            b = b.union(item.box)
        avg_c = sum(item.confidence for item in grp) / len(grp)
        lines.append(
            OcrLine(
                line_id=f"p{page_index}_ocrl{idx}",
                text=" ".join(item.text for item in grp),
                box=b,
                confidence=round(avg_c, 2),
                words=tuple(grp),
            )
        )
    return lines


def _enhance_dot_matrix_and_faint_punctuation(gray_img: Image.Image) -> Image.Image:
    """Connect dot-matrix pins and preserve tiny decimal points, parentheses, and minus signs."""
    if cv2 is None:
        from PIL import ImageFilter
        return gray_img.convert("L").filter(ImageFilter.SHARPEN)
    arr = np.asarray(gray_img.convert("L"), dtype=np.uint8)
    inv = 255 - arr
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2, 2))
    closed = cv2.morphologyEx(inv, cv2.MORPH_CLOSE, kernel, iterations=1)
    restored = 255 - closed
    blur = cv2.GaussianBlur(restored, (0, 0), sigmaX=1.0)
    sharp = cv2.addWeighted(restored, 1.45, blur, -0.45, 0)
    return Image.fromarray(np.clip(sharp, 0, 255).astype(np.uint8), mode="L")


_WELL_FORMED_AMOUNT_RE = re.compile(
    r"^(?:\(\s*[$€£]?\d{1,3}(?:,\d{3})*(?:\.\d{2})?\s*\)|[$€£]?[-−]?\d{1,3}(?:,\d{3})*\.\d{2}-?)$"
)
_BROKEN_AMOUNT_HINT_RE = re.compile(r"(?:\$\d*(?:/|\||[A-Za-z])|\d,\d{4,}|\d{4,}\d{2}$)")
_FINANCIAL_WHITELIST = "0123456789.,$()-+%#"
# OCR money token that is syntactically parseable but shows exactly ONE fractional digit while carrying a
# currency symbol or thousands grouping (e.g. "$12,345.7"): printed money almost always shows two cents
# digits, so on a scan this usually means a cents glyph was lost or split off (slash/fold fragments).
# It is never treated as a clean amount; it triggers local re-recognition and stays visibly uncertain.
_INCOMPLETE_CENTS_RE = re.compile(r"^[(\-−]*(?:[$€£¥]\s*\d+|[$€£¥]?\s*\d{1,3}(?:,\d{3})+)\.\d[)\-]?$")
_INCOMPLETE_CENTS_REASON = "Currency amount shows a single cents digit; a cents glyph may be missing or split off"


def _looks_incomplete_cents(txt: str) -> bool:
    return bool(_INCOMPLETE_CENTS_RE.match((txt or "").strip()))


def _page_has_visible_ink(img: Image.Image) -> bool:
    arr = np.asarray(img.convert("L"), dtype=np.uint8)
    return float(np.mean(arr < 190)) >= 0.0015


def _is_financial_candidate_token(txt: str) -> bool:
    s = (txt or "").strip()
    if not s or s.startswith("#"):
        return False
    if re.fullmatch(r"(19|20)\d{2}", s):
        return False
    return bool(
        any(ch in s for ch in ("$", "€", "£", "¥"))
        or (any(ch.isdigit() for ch in s) and any(ch in s for ch in (".", ",", "(", ")", "/")))
    )


def _check_printed_total_contradiction(raw_words: list[dict[str, Any]]) -> tuple[bool, dict[str, Any] | None]:
    """Non-mutating check: detect when a printed Total/Net Total line contradicts extracted detail amounts."""
    from decimal import Decimal
    from .financial_reconstructor import diagnose_and_reconstruct_financial_token

    if len(raw_words) < 4:
        return False, None
    # Group into visual lines by y-center
    lines_map: list[list[dict[str, Any]]] = []
    for w in sorted(raw_words, key=lambda x: (float(x["box"][1]), float(x["box"][0]))):
        cy = (float(w["box"][1]) + float(w["box"][3])) * 0.5
        h = max(0.006, float(w["box"][3]) - float(w["box"][1]))
        if lines_map:
            prev_cy = (float(lines_map[-1][0]["box"][1]) + float(lines_map[-1][0]["box"][3])) * 0.5
            if abs(cy - prev_cy) <= max(h * 0.85, 0.015):
                lines_map[-1].append(w)
                continue
        lines_map.append([w])

    detail_vals: list[Decimal] = []
    for ln in lines_map:
        ln_text = " ".join(w["text"] for w in ln).lower()
        row_amts: list[Decimal] = []
        for w in ln:
            if _is_financial_candidate_token(w["text"]):
                d = diagnose_and_reconstruct_financial_token(w["text"])
                if d.is_valid_strict and d.parsed_decimal is not None:
                    row_amts.append(d.parsed_decimal)
        if not row_amts:
            continue
        is_total_line = any(k in ln_text for k in ("total", "subtotal", "net due", "balance due", "amount due"))
        if is_total_line and len(detail_vals) >= 2:
            stated = row_amts[-1]
            computed = sum(detail_vals, Decimal("0"))
            if computed != stated and abs(stated - computed) >= Decimal("0.01"):
                return True, {
                    "computed": str(computed),
                    "stated": str(stated),
                    "difference": str(stated - computed),
                }
            detail_vals = []
        elif not is_total_line:
            detail_vals.append(row_amts[-1])
    return False, None


def _diagnose_backend_financial_quality(
    raw_words: list[dict[str, Any]],
    img: Image.Image,
    frag_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate all Milestone 78 document-quality & accounting-syntax arbitration signals."""
    from .financial_reconstructor import diagnose_and_reconstruct_financial_token

    pw, ph = img.size
    has_ink = _page_has_visible_ink(img)
    mean_conf = round(sum(float(w["conf"]) for w in raw_words) / len(raw_words), 2) if raw_words else 0.0
    char_heights_px = [max(1.0, (float(w["box"][3]) - float(w["box"][1])) * ph) for w in raw_words]
    est_char_h = round(sorted(char_heights_px)[len(char_heights_px) // 2], 1) if char_heights_px else 0.0

    fin_words = [w for w in raw_words if _is_financial_candidate_token(w["text"])]
    malformed_tokens: list[dict[str, Any]] = []
    low_conf_fin: list[str] = []
    valid_fin_count = 0

    for w in fin_words:
        diag = diagnose_and_reconstruct_financial_token(w["text"])
        if diag.is_valid_strict and _looks_incomplete_cents(w["text"]):
            malformed_tokens.append({"text": w["text"], "conf": w["conf"], "anomalies": ["incomplete_cents_digit"]})
        elif diag.is_valid_strict:
            valid_fin_count += 1
        elif diag.requires_second_pass or diag.anomalies:
            malformed_tokens.append({"text": w["text"], "conf": w["conf"], "anomalies": list(diag.anomalies)})
        if float(w["conf"]) < 84.0:
            low_conf_fin.append(w["text"])

    total_contradiction, total_info = _check_printed_total_contradiction(raw_words)
    num_density = round(len(fin_words) / max(1, len(raw_words)), 3)

    retry_triggers: list[str] = []
    if len(raw_words) == 0 and has_ink:
        retry_triggers.append("empty_text_on_inked_page")
    if malformed_tokens:
        retry_triggers.append(f"malformed_financial_amount:{malformed_tokens[0]['text']}")
    if frag_events:
        retry_triggers.append(f"fragmented_financial_tokens:{len(frag_events)}")
    if raw_words and mean_conf < 68.0:
        retry_triggers.append(f"low_page_confidence:{mean_conf:.1f}")
    if low_conf_fin:
        retry_triggers.append(f"low_financial_confidence:{len(low_conf_fin)}")
    if total_contradiction:
        retry_triggers.append("printed_total_contradiction")
    has_currency_sym = any(any(c in w["text"] for c in ("$", "€", "£")) for w in raw_words)
    if has_currency_sym and valid_fin_count == 0:
        retry_triggers.append("missing_valid_financial_fields")

    return {
        "effectiveWidthPx": pw,
        "effectiveHeightPx": ph,
        "estimatedCharHeightPx": est_char_h,
        "wordCount": len(raw_words),
        "financialTokenCount": len(fin_words),
        "validFinancialCount": valid_fin_count,
        "numericalDensity": num_density,
        "meanConfidence": mean_conf,
        "malformedFinancialTokens": malformed_tokens,
        "fragmentationCount": len(frag_events),
        "lowConfidenceFinancialCount": len(low_conf_fin),
        "printedTotalContradiction": total_contradiction,
        "totalCheckDetails": total_info,
        "retryTriggers": retry_triggers,
    }


def _score_ocr_pass(raw_words: list[dict[str, Any]]) -> float:
    """Quality score favoring readable words, STRICT valid financial amounts, and penalizing malformed syntax heavily."""
    from .financial_reconstructor import diagnose_and_reconstruct_financial_token

    if not raw_words:
        return 0.0
    total_chars = sum(len(w["text"]) for w in raw_words)
    alnum_chars = sum(sum(1 for ch in w["text"] if ch.isalnum() or ch in "$€£.,()-+%#") for w in raw_words)
    noise_chars = sum(sum(1 for ch in w["text"] if ch in "/|\\~`^“”‘’") for w in raw_words)
    mean_conf = sum(float(w["conf"]) for w in raw_words) / len(raw_words)

    well_formed_amts = 0
    malformed_amts = 0
    for w in raw_words:
        txt = w["text"]
        if _is_financial_candidate_token(txt):
            diag = diagnose_and_reconstruct_financial_token(txt)
            if diag.is_valid_strict and _looks_incomplete_cents(txt):
                malformed_amts += 1
            elif diag.is_valid_strict:
                well_formed_amts += 1
            elif diag.requires_second_pass or diag.anomalies:
                malformed_amts += 1
        elif _BROKEN_AMOUNT_HINT_RE.search(txt):
            malformed_amts += 1

    digit_words = sum(1 for w in raw_words if any(ch.isdigit() for ch in w["text"]))
    alnum_ratio = alnum_chars / max(1, total_chars)
    total_bad, _ = _check_printed_total_contradiction(raw_words)
    score = (
        mean_conf * 1.10
        + min(len(raw_words), 40) * 1.8
        + well_formed_amts * 32.0
        + digit_words * 4.5
        + alnum_ratio * 22.0
        - noise_chars * 16.0
        - malformed_amts * 45.0
        - (35.0 if total_bad else 0.0)
    )
    return round(score, 3)


def _pass_needs_candidate_search(raw_words: list[dict[str, Any]], img: Image.Image) -> tuple[bool, str | None]:
    diag = _diagnose_backend_financial_quality(raw_words, img, [])
    if diag["retryTriggers"]:
        return True, diag["retryTriggers"][0]
    if diag["meanConfidence"] < 82.0 and raw_words:
        return True, f"low_mean_confidence:{diag['meanConfidence']:.1f}"
    return False, None


def _run_tesseract_multipass(
    exe: str,
    work_img: Image.Image,
    prep: PreprocessResult,
    opts: OcrOptions,
) -> tuple[list[dict[str, Any]], int, str, Image.Image, str]:
    """Run guarded OSD + multi-pass preprocessing candidate selection on Tesseract (Milestone 55 / DI-003)."""
    orient_deg = 0
    script = "Latin"
    best_img = prep.ocr_image
    best_cand_name = "primary_gray"

    def read_carefully(image: Image.Image) -> list[dict[str, Any]]:
        def one_pass(sized: Image.Image, layout: str) -> list[dict[str, Any]]:
            psm = opts.psm if layout == "block" else ocr_careful.TESSERACT_LAYOUTS[layout]
            return _run_tesseract_tsv(exe, sized, lang=opts.languages, psm=psm)

        return _settled_words(image, prep, one_pass, ocr_careful.TESSERACT_PLAN, fives_as_dollars=True)

    best_words = read_carefully(prep.ocr_image)
    best_score = _score_ocr_pass(best_words)
    best_mean_conf = (sum(float(w["conf"]) for w in best_words) / len(best_words)) if best_words else 0.0

    if (opts.auto_detect_language or opts.preprocess.auto_orient) and (len(best_words) < 2 or best_mean_conf < 78.0):
        with tempfile.TemporaryDirectory(prefix="ledgerpdf-osd-") as tmp:
            osd_png = os.path.join(tmp, "osd.png")
            prep.ocr_image.save(osd_png, format="PNG")
            osd_rot, script, osd_conf = _tesseract_osd(exe, osd_png)
        if opts.preprocess.auto_orient and osd_rot in (90, 180, 270) and (osd_conf >= 4.0 or best_score < 95.0):
            rot_img = prep.ocr_image.rotate(-osd_rot, expand=True, fillcolor=255)
            rot_words = read_carefully(rot_img)
            rot_score = _score_ocr_pass(rot_words)
            if rot_score > best_score + 12.0:
                prep.ocr_image = rot_img
                prep.orientation_applied_deg = osd_rot
                prep.steps.append(f"auto_oriented:{osd_rot}deg")
                orient_deg = osd_rot
                best_img = rot_img
                best_words = rot_words
                best_score = rot_score

    needs_more, _reason = _pass_needs_candidate_search(best_words, best_img)
    if needs_more:
        candidates = generate_preprocess_candidates(work_img, prep)
        priority_names = ("otsu_binary", "dark_ink_isolated", "line_removed_binary", "pil_binary", "pil_sharpen")
        selected_cands = [c for c in candidates if c[0] in priority_names][:3]
        for cand_name, cand_img in selected_cands:
            c_words = _run_tesseract_tsv(exe, cand_img, lang=opts.languages, psm=opts.psm, timeout_s=20)
            c_score = _score_ocr_pass(c_words)
            # An amount split at a lost comma scores as two valid amounts, so the score alone would
            # let one pass replace a whole amount that was already read with its two halves.
            if c_score > best_score + 1.5 and not ocr_careful.divides_an_amount(
                [(w["text"], w["box"]) for w in c_words], [(w["text"], w["box"]) for w in best_words]
            ):
                best_score = c_score
                best_words = c_words
                best_img = cand_img
                best_cand_name = cand_name
                if not _pass_needs_candidate_search(c_words, cand_img)[0]:
                    break
        if best_cand_name != "primary_gray":
            prep.steps.append(f"multipass_selected:{best_cand_name}")
            prep.ocr_image = best_img

    return best_words, orient_deg, script, best_img, best_cand_name


def _settled_words(image: Image.Image, prep: PreprocessResult, one_pass: Any, plan: Any, **traits: Any) -> list[dict[str, Any]]:
    """Read an image several times and settle its figures (see ocr_careful)."""

    def read(sized: Image.Image, layout: str) -> list[dict]:
        return [{**w, "t": w["text"]} for w in one_pass(sized, layout)]

    words = ocr_careful.read_page(image, prep.ocr_dpi, read, plan, **traits)
    for word in words:
        word["text"] = word.pop("t")
        word["settled"] = not word.get("review")
    return words


def _settled_by_another_backend(
    word: dict[str, Any], active_backend: str, word_sets: list[tuple[str, list[dict[str, Any]]]]
) -> str | None:
    """The other engine's settled amount for a figure this engine's own readings disagreed on.

    The word stays marked for review: only the better evidenced text is shown.
    """
    if word.get("settled") is not False:
        return None
    from .financial_reconstructor import diagnose_and_reconstruct_financial_token

    for backend, words in word_sets:
        if backend == active_backend:
            continue
        peer = max(words, key=lambda w: _box_iou_list(word["box"], w["box"]), default=None)
        if (
            peer is not None
            and peer.get("settled")
            and _box_iou_list(word["box"], peer["box"]) >= 0.25
            and _is_financial_candidate_token(peer["text"])
            and diagnose_and_reconstruct_financial_token(peer["text"]).is_valid_strict
        ):
            return str(peer["text"])
    return None


def _run_single_backend(
    backend_name: str,
    work_img: Image.Image,
    prep: PreprocessResult,
    opts: OcrOptions,
) -> tuple[list[dict[str, Any]], int, str]:
    if backend_name == "tesseract":
        exe = _find_tesseract_exe()
        if not exe:
            raise DocumentIntelligenceError("OCR_BACKEND_UNAVAILABLE", "Tesseract executable not found.")
        words, orient_deg, script, _, _ = _run_tesseract_multipass(exe, work_img, prep, opts)
        return words, orient_deg, script

    if backend_name == "macos-vision":
        from .. import ocr_vision

        def one_pass(sized: Image.Image, _layout: str) -> list[dict[str, Any]]:
            with tempfile.TemporaryDirectory(prefix="ledgerpdf-vision-") as tmp:
                v_png = os.path.join(tmp, "page.png")
                sized.save(v_png, format="PNG")
                v_words, v_err = ocr_vision.read(v_png)
            if v_err:
                raise DocumentIntelligenceError("OCR_FAILED", f"macOS Vision OCR error: {v_err}")
            out: list[dict[str, Any]] = []
            for i_w, vw in enumerate(v_words or []):
                txt = str(vw.get("t", "")).strip()
                if not txt:
                    continue
                out.append({
                    "text": txt,
                    "conf": normalize_ocr_confidence(vw.get("conf", 95.0), scale="0_100"),
                    "box": vw["box"],
                    "block_num": 1,
                    "line_num": i_w + 1,
                })
            return out

        return _settled_words(prep.ocr_image, prep, one_pass, ocr_careful.VISION_PLAN), 0, "Latin"

    if backend_name == "onnxruntime":
        model_path = _resolve_onnx_model(opts.onnx_model_path)
        if model_path is None:
            raise DocumentIntelligenceError("OCR_BACKEND_UNAVAILABLE", "No local ONNX OCR model file configured.")
        return _run_onnx_ocr_words(prep.ocr_image, model_path, charset_path=opts.onnx_charset_path), 0, "Latin"

    if backend_name == "windows-ocr":  # pragma: no cover
        raise DocumentIntelligenceError("OCR_BACKEND_UNAVAILABLE", "Windows WinRT OCR requires Windows desktop runtime.")

    raise DocumentIntelligenceError("UNKNOWN_OCR_BACKEND", f"Unknown OCR backend '{backend_name}'.")


def _box_iou_list(a: list[float], b: list[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    aa = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    ba = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(1e-9, aa + ba - inter)


def ocr_image_region(
    image: Image.Image,
    *,
    file_sha256: str,
    page_index: int,
    options: OcrOptions | None = None,
    region: BBox | None = None,
    dpi: float = OCR_DPI,
) -> OcrPageResult:
    """Run preprocessing + Milestone 78 Intelligent Multi-Engine OCR Arbitration + Milestone 79 Consensus."""
    from .financial_consensus import EngineObservation, compute_financial_consensus
    from .financial_reconstructor import diagnose_and_reconstruct_financial_token, merge_fragmented_financial_tokens

    opts = options or OcrOptions()
    requested_backend = (opts.backend_by_page or {}).get(page_index, opts.backend)
    if (requested_backend or "auto").strip().lower() == "auto":
        # The same diagnostic override ordinary page reading honors (see ocr.py). It is as strict
        # as an explicit request: an unavailable engine is an error, never a silent substitute.
        requested_backend = os.environ.get("WPT_OCR_ENGINE") or requested_backend
    backend_candidates = candidate_ocr_backends(requested_backend, onnx_model_path=opts.onnx_model_path)
    is_auto = (requested_backend or "auto").strip().lower() == "auto"

    work_img = image
    reg_x0, reg_y0, reg_w, reg_h = 0.0, 0.0, 1.0, 1.0
    if region is not None:
        iw, ih = image.size
        crop_px = (
            max(0, int(region.x0 * iw)),
            max(0, int(region.y0 * ih)),
            min(iw, int(region.x1 * iw)),
            min(ih, int(region.y1 * ih)),
        )
        work_img = image.crop(crop_px)
        reg_x0, reg_y0 = region.x0, region.y0
        reg_w, reg_h = max(region.width, 1e-6), max(region.height, 1e-6)

    prep: PreprocessResult = preprocess_for_ocr(work_img, opts.preprocess)
    prep.ocr_dpi = dpi * prep.scale_factor
    if opts.dot_matrix_mode:
        prep.ocr_image = _enhance_dot_matrix_and_faint_punctuation(prep.ocr_image)
        prep.steps.append("dot_matrix_and_faint_punctuation_recovery")

    attempted_backends: list[str] = []
    alternative_results: list[dict[str, Any]] = []
    backend_conflicts: list[dict[str, Any]] = []
    all_backend_word_sets: list[tuple[str, list[dict[str, Any]]]] = []
    retry_reason: str | None = None
    warnings: list[str] = []
    arbitration_diag: dict[str, Any] = {}

    active_backend = backend_candidates[0]
    raw_words: list[dict[str, Any]] = []
    orient_deg = 0
    script = "Latin"
    best_backend_score = -1e9

    for idx_b, cand_backend in enumerate(backend_candidates):
        attempted_backends.append(cand_backend)
        try:
            b_words_raw, b_orient, b_script = _run_single_backend(cand_backend, work_img, prep, opts)
        except DocumentIntelligenceError as exc:
            if not is_auto or idx_b == len(backend_candidates) - 1:
                if best_backend_score > -1e8:
                    break
                raise
            retry_reason = f"{cand_backend}_error:{exc.code}"
            alternative_results.append({"backend": cand_backend, "wordCount": 0, "error": exc.code})
            continue

        # Merge fragmented tokens (e.g. "$304," + "102.75" or "$627,130." + "/5") so syntax checks catch them!
        b_words, frag_events = merge_fragmented_financial_tokens(b_words_raw)
        all_backend_word_sets.append((cand_backend, b_words))
        b_diag = _diagnose_backend_financial_quality(b_words, prep.ocr_image, frag_events)
        b_score = _score_ocr_pass(b_words)
        b_text = " ".join(w["text"] for w in b_words)

        alternative_results.append({
            "backend": cand_backend,
            "wordCount": len(b_words),
            "meanConfidence": b_diag["meanConfidence"],
            "qualityScore": b_score,
            "financialTokens": b_diag["financialTokenCount"],
            "validFinancialTokens": b_diag["validFinancialCount"],
            "malformedFinancialTokens": len(b_diag["malformedFinancialTokens"]),
            "fragmentationCount": b_diag["fragmentationCount"],
            "printedTotalContradiction": b_diag["printedTotalContradiction"],
            "retryTriggers": b_diag["retryTriggers"],
            "previewText": b_text[:160],
        })

        if b_score > best_backend_score:
            if best_backend_score > -1e8 and raw_words:
                backend_conflicts.append({
                    "previousBackend": active_backend,
                    "newBackend": cand_backend,
                    "previousText": " ".join(w["text"] for w in raw_words)[:160],
                    "newText": b_text[:160],
                })
            active_backend = cand_backend
            raw_words = b_words
            orient_deg = b_orient
            script = b_script
            best_backend_score = b_score
            arbitration_diag = b_diag

        if not is_auto:
            break

        # Milestone 78: Automatic quality & financial-accuracy arbitration!
        triggers = list(b_diag["retryTriggers"])
        # On financial pages (numerical density >= 0.08 or >= 2 financial amounts), cross-verify macos-vision
        # with Tesseract when available because independent Apple Silicon testing proved Vision misreads amounts!
        if (
            cand_backend == "macos-vision"
            and (b_diag["financialTokenCount"] >= 2 or b_diag["numericalDensity"] >= 0.08)
            and idx_b + 1 < len(backend_candidates)
        ):
            triggers.append("financial_document_cross_verification_policy")

        if triggers and idx_b + 1 < len(backend_candidates):
            if triggers[0] == "empty_text_on_inked_page":
                retry_reason = f"{cand_backend}_returned_empty_text_on_inked_page"
            else:
                retry_reason = f"{cand_backend}:{triggers[0]}"
            warnings.append(
                f"Auto OCR arbitration: retrying after {cand_backend} triggered {triggers}; checking {backend_candidates[idx_b + 1]}."
            )
            continue
        break

    def _full_page_box(raw_box: Any) -> BBox:
        mapped = prep.map_box_to_original(tuple(float(v) for v in raw_box))
        return BBox(
            round(max(0.0, min(1.0, reg_x0 + mapped[0] * reg_w)), 5),
            round(max(0.0, min(1.0, reg_y0 + mapped[1] * reg_h)), 5),
            round(max(0.0, min(1.0, reg_x0 + mapped[2] * reg_w)), 5),
            round(max(0.0, min(1.0, reg_y0 + mapped[3] * reg_h)), 5),
        )

    # Emit words in visual reading order computed on the FINAL page boxes (the same boxes and grouping
    # `_rebuild_lines` uses), so word ids, consensus field ids, `page.words` and `page.text` agree.
    # Backend-native order is not trusted: Vision/Tesseract word tops differ per glyph shape.
    if len(raw_words) > 1:
        from .financial_reconstructor import reading_order_line_groups

        full_boxes_for_order = [_full_page_box(rw["box"]) for rw in raw_words]
        order_groups = reading_order_line_groups([(b.x0, b.y0, b.x1, b.y1) for b in full_boxes_for_order])
        raw_words = [raw_words[i] for grp in order_groups for i in grp]

    # Selective 3x upscaled financial ROI re-recognition (available via Tesseract even if primary was macos-vision!)
    pw, ph = prep.ocr_image.size
    tess_exe = _find_tesseract_exe() if (is_auto or active_backend == "tesseract") else None
    words_out: list[OcrWord] = []
    consensus_records: list[dict[str, Any]] = []
    page_total_contradiction = bool(arbitration_diag.get("printedTotalContradiction", False))

    for idx, rw in enumerate(raw_words):
        settled_elsewhere = _settled_by_another_backend(rw, active_backend, all_backend_word_sets)
        txt = settled_elsewhere or rw["text"]
        conf = float(rw["conf"])
        reproc = bool(settled_elsewhere)
        is_fin = _is_financial_candidate_token(txt)
        diag_before = diagnose_and_reconstruct_financial_token(txt) if is_fin else None
        incomplete_before = bool(is_fin and _looks_incomplete_cents(txt))
        clean_before = bool(diag_before and diag_before.is_valid_strict and not incomplete_before)
        obs_list: list[EngineObservation] = []

        # Collect observations from ALL attempted backends at this bounding box!
        if is_fin:
            for b_name, b_wlist in all_backend_word_sets:
                best_peer = None
                best_iou = 0.0
                for pw_item in b_wlist:
                    iou = _box_iou_list(rw["box"], pw_item["box"])
                    if iou > best_iou:
                        best_iou = iou
                        best_peer = pw_item
                if best_peer is not None and best_iou >= 0.25:
                    obs_list.append(
                        EngineObservation(
                            backend=b_name,
                            raw_text=str(best_peer["text"]),
                            raw_confidence=float(best_peer["conf"]),
                            preprocess_config=",".join(prep.steps[-3:]) or "primary_gray",
                            page_index=page_index,
                        )
                    )
            if not obs_list:
                obs_list.append(
                    EngineObservation(
                        backend=active_backend,
                        raw_text=txt,
                        raw_confidence=conf,
                        preprocess_config=",".join(prep.steps[-3:]) or "primary_gray",
                        page_index=page_index,
                    )
                )

        should_retry_word = bool(
            tess_exe
            and "settled" not in rw  # already read several times, close-ups included
            and opts.reprocess_low_confidence
            and (
                conf < REPROCESS_CONF_FLOOR
                or (is_fin and (rw.get("fragmented") or not clean_before or conf < 90.0))
            )
        )
        if should_retry_word and tess_exe is not None:
            bx0, by0, bx1, by1 = rw["box"]
            pad = 10
            cx0 = max(0, int(bx0 * pw) - pad)
            cy0 = max(0, int(by0 * ph) - pad)
            cx1 = min(pw, int(bx1 * pw) + pad)
            cy1 = min(ph, int(by1 * ph) + pad)
            if cx1 - cx0 >= 6 and cy1 - cy0 >= 6:
                crop = prep.ocr_image.crop((cx0, cy0, cx1, cy1))
                up = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.BICUBIC)
                arr_u = np.asarray(up, dtype=np.uint8)
                if cv2 is not None:
                    _, bw_u = cv2.threshold(arr_u, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                else:
                    thresh = int(np.mean(arr_u))
                    bw_u = np.where(arr_u > thresh, 255, 0).astype(np.uint8)
                extra = ["-c", f"tessedit_char_whitelist={_FINANCIAL_WHITELIST}"] if is_fin else None
                retry = _run_tesseract_tsv(tess_exe, Image.fromarray(bw_u, mode="L"), lang=opts.languages, psm=7, extra_args=extra)
                if retry:
                    joined_txt = "".join(item["text"] for item in retry)
                    avg_r_conf = round(sum(item["conf"] for item in retry) / len(retry), 2)
                    r_diag = diagnose_and_reconstruct_financial_token(joined_txt) if is_fin else None
                    if is_fin:
                        obs_list.append(
                            EngineObservation(
                                backend="tesseract_roi_3x",
                                raw_text=joined_txt,
                                raw_confidence=avg_r_conf,
                                preprocess_config="3x_bicubic_otsu_psm7_whitelist",
                                page_index=page_index,
                            )
                        )
                    r_clean = bool(r_diag and r_diag.is_valid_strict and not _looks_incomplete_cents(joined_txt))
                    improved_syntax = bool(r_clean and (diag_before is None or not clean_before))
                    if improved_syntax or (avg_r_conf > conf + 2.0 and joined_txt and (not is_fin or r_clean)):
                        txt = joined_txt
                        conf = avg_r_conf
                        reproc = True

        full_box = _full_page_box(rw["box"])
        susp, susp_reasons = _flag_suspicious(txt, conf)
        if rw.get("settled") is False:
            susp = True
            susp_reasons = tuple(sorted(set(susp_reasons) | {"Repeated readings of this figure disagree"}))
        incomplete_final = bool(is_fin and _looks_incomplete_cents(txt))
        if incomplete_final:
            susp = True
            susp_reasons = tuple(sorted(set(susp_reasons) | {_INCOMPLETE_CENTS_REASON}))

        if is_fin:
            crec = compute_financial_consensus(
                field_id=f"p{page_index}_fin{idx}",
                observations=obs_list,
                page_index=page_index,
                box=full_box,
                arithmetic_contradiction=page_total_contradiction,
            )
            if incomplete_final and crec.review_status in ("VERIFIED", "HIGH_CONFIDENCE"):
                # Parseable but not trustworthy money: keep the value visible, never present it as clean.
                crec.review_status = "REVIEW_RECOMMENDED"
                crec.requires_human_review = True
                crec.calibrated_confidence = min(crec.calibrated_confidence, 71.0)
                crec.reasons.append("incomplete_cents_digit")
            consensus_records.append(crec.to_dict())
            if crec.requires_human_review:
                susp = True
                susp_reasons = tuple(sorted(set(susp_reasons) | {f"consensus:{crec.review_status}"}))
            # Never present a CONFLICTING/AMBIGUOUS/UNREADABLE token as high confidence!
            if crec.review_status in ("CONFLICTING", "AMBIGUOUS", "UNREADABLE"):
                conf = min(conf, crec.calibrated_confidence)

        words_out.append(
            OcrWord(
                word_id=f"p{page_index}_ocrw{idx}",
                text=txt,
                box=full_box,
                confidence=conf,
                line_num=rw["line_num"],
                block_num=rw["block_num"],
                engine=active_backend,
                language=opts.languages,
                reprocessed=reproc,
                suspicious=susp,
                suspicious_reasons=susp_reasons,
                source_ref=SourceRef(
                    file_sha256=file_sha256,
                    page_index=page_index,
                    page_number=page_index + 1,
                    box=full_box,
                    provenance="ocr",
                    confidence=round(conf / 100.0, 4),
                    engine=active_backend,
                ),
            )
        )

    lines = _rebuild_lines(words_out, page_index)
    unrec = _detect_unrecognized_regions(prep.ocr_image, words_out, prep) if region is None else []
    page_conf = sum(w.confidence for w in words_out) / len(words_out) if words_out else 0.0
    return OcrPageResult(
        page_index=page_index,
        page_number=page_index + 1,
        skipped_native_text=False,
        had_existing_ocr_layer=False,
        engine=active_backend,
        languages=opts.languages,
        detected_script=script,
        orientation_deg=orient_deg,
        page_confidence=round(page_conf, 2),
        words=words_out,
        lines=lines,
        suspicious_words=[w for w in words_out if w.suspicious],
        unrecognized_regions=unrec,
        preprocess_steps=prep.steps,
        warnings=warnings,
        requested_backend=requested_backend,
        attempted_backends=attempted_backends,
        selected_backend=active_backend,
        retry_reason=retry_reason,
        alternative_results=alternative_results,
        backend_conflicts=backend_conflicts,
        financial_consensus=consensus_records,
        arbitration_diagnostics=arbitration_diag,
    )


@dataclass
class OcrEngineConflict:
    box: BBox
    candidates: list[dict[str, Any]]
    requires_human_review: bool = True
    selected_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "box": self.box.to_list(),
            "candidates": self.candidates,
            "requiresHumanReview": self.requires_human_review,
            "selectedText": self.selected_text,
        }


def compare_ocr_results_for_review(
    primary: OcrPageResult,
    secondary: OcrPageResult,
) -> dict[str, Any]:
    """Compare two OCR passes/backends and surface conflicting words for human review."""
    conflicts: list[OcrEngineConflict] = []
    agreed = 0
    for w1 in primary.words:
        best_w2: OcrWord | None = None
        best_ov = 0.0
        for w2 in secondary.words:
            if w1.box.intersects(w2.box, pad=0.004):
                ix0, iy0 = max(w1.box.x0, w2.box.x0), max(w1.box.y0, w2.box.y0)
                ix1, iy1 = min(w1.box.x1, w2.box.x1), min(w1.box.y1, w2.box.y1)
                inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
                union = max(1e-9, w1.box.width * w1.box.height + w2.box.width * w2.box.height - inter)
                iou = inter / union
                if iou > best_ov:
                    best_ov = iou
                    best_w2 = w2
        if best_w2 is not None and best_w2.text == w1.text:
            agreed += 1
        else:
            cands = [{"engine": w1.engine, "text": w1.text, "confidence": w1.confidence}]
            if best_w2 is not None:
                cands.append({"engine": best_w2.engine, "text": best_w2.text, "confidence": best_w2.confidence})
            conflicts.append(OcrEngineConflict(box=w1.box, candidates=cands))

    return {
        "primaryEngine": primary.engine,
        "secondaryEngine": secondary.engine,
        "agreedWords": agreed,
        "conflictCount": len(conflicts),
        "conflicts": [c.to_dict() for c in conflicts],
    }


def verify_searchable_pdf_appearance(
    original_pdf: str | Path,
    searchable_pdf: str | Path,
    *,
    dpi: int = 120,
) -> dict[str, Any]:
    """Verify Searchable PDF appearance using TWO independent rendering engines (PDFium + Poppler pdftoppm)."""
    orig = Path(original_pdf)
    srch = Path(searchable_pdf)
    report: dict[str, Any] = {"engines": {}}

    d1 = pdfium.PdfDocument(str(orig))
    d2 = pdfium.PdfDocument(str(srch))
    try:
        n = min(len(d1), len(d2))
        diffs_pdfium: list[float] = []
        for i in range(n):
            a = np.asarray(d1[i].render(scale=dpi / 72.0).to_pil().convert("RGB"), dtype=np.float32)
            b_pil = d2[i].render(scale=dpi / 72.0).to_pil().convert("RGB")
            if b_pil.size != (a.shape[1], a.shape[0]):
                b_pil = b_pil.resize((a.shape[1], a.shape[0]))
            b = np.asarray(b_pil, dtype=np.float32)
            diffs_pdfium.append(float(np.mean(np.abs(a - b))))
        report["engines"]["pypdfium2"] = {
            "pagesCompared": n,
            "maxMeanAbsPixelDiff": round(max(diffs_pdfium) if diffs_pdfium else 0.0, 5),
            "appearancePreserved": all(d <= 1.0 for d in diffs_pdfium),
        }
    finally:
        d1.close()
        d2.close()

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        with tempfile.TemporaryDirectory(prefix="ledgerpdf-poppler-") as td:
            subprocess.run([pdftoppm, "-png", "-r", str(dpi), str(orig), os.path.join(td, "orig")], check=True, capture_output=True)
            subprocess.run([pdftoppm, "-png", "-r", str(dpi), str(srch), os.path.join(td, "srch")], check=True, capture_output=True)
            o_pngs = sorted(Path(td).glob("orig-*.png"))
            s_pngs = sorted(Path(td).glob("srch-*.png"))
            diffs_pop: list[float] = []
            for op, sp in zip(o_pngs, s_pngs):
                a = np.asarray(Image.open(op).convert("RGB"), dtype=np.float32)
                b = np.asarray(Image.open(sp).convert("RGB").resize((a.shape[1], a.shape[0])), dtype=np.float32)
                diffs_pop.append(float(np.mean(np.abs(a - b))))
            report["engines"]["poppler_pdftoppm"] = {
                "pagesCompared": len(diffs_pop),
                "maxMeanAbsPixelDiff": round(max(diffs_pop) if diffs_pop else 0.0, 5),
                "appearancePreserved": all(d <= 1.0 for d in diffs_pop),
            }

    report["allRenderersPreserved"] = all(e["appearancePreserved"] for e in report["engines"].values())
    return report


def ocr_pdf(
    path: str,
    *,
    options: OcrOptions | None = None,
    progress_cb: ProgressCallback = None,
    cancel: CancelToken = None,
) -> dict[str, Any]:
    """Run local OCR on a full PDF, selected pages, or a selected region."""
    opts = options or OcrOptions()
    check_cancelled(cancel, "ocr_init")
    try:
        data, file_sha = read_pdf_snapshot(path, operation="Local OCR")
    except OSError as exc:
        raise DocumentIntelligenceError("UNREADABLE_PDF", "Choose a readable regular PDF file.") from exc
    except ValueError as exc:
        raise DocumentIntelligenceError("INVALID_PDF", str(exc)) from exc
    doc_model = analyze_pdf(
        path,
        expected_sha256=file_sha,
        options=AnalysisOptions(page_indices=opts.page_indices, detect_handwriting=False),
        cancel=cancel,
    )

    from . import PDFIUM_LOCK
    results: list[OcrPageResult] = []
    total = len(doc_model.pages)
    for step, pm in enumerate(doc_model.pages):
        check_cancelled(cancel, f"ocr_page_{pm.page_number}")
        has_existing_ocr = pm.classification.has_existing_ocr_layer
        has_trustworthy_native = (
            pm.classification.source_kind == "born_digital"
            and not pm.classification.defective_text_layer
            and not has_existing_ocr
            and len(pm.words) > 0
        )
        if opts.preserve_native_text and has_trustworthy_native and opts.region is None:
            results.append(
                OcrPageResult(
                    page_index=pm.page_index,
                    page_number=pm.page_number,
                    skipped_native_text=True,
                    had_existing_ocr_layer=False,
                    engine="native_preserved",
                    languages=opts.languages,
                    detected_script=",".join(pm.classification.detected_scripts) or "Latin",
                    orientation_deg=pm.rotation,
                    page_confidence=100.0,
                    words=[],
                    lines=[],
                    suspicious_words=[],
                    unrecognized_regions=[],
                    preprocess_steps=[],
                    warnings=["Preserved trustworthy native digital text layer; OCR skipped."],
                )
            )
            emit_progress(progress_cb, step + 1, total, "ocr")
            continue

        if has_existing_ocr and not opts.replace_existing_ocr and opts.region is None:
            results.append(
                OcrPageResult(
                    page_index=pm.page_index,
                    page_number=pm.page_number,
                    skipped_native_text=True,
                    had_existing_ocr_layer=True,
                    engine="existing_ocr_preserved",
                    languages=opts.languages,
                    detected_script=",".join(pm.classification.detected_scripts) or "Latin",
                    orientation_deg=pm.rotation,
                    page_confidence=85.0,
                    words=[],
                    lines=[],
                    suspicious_words=[],
                    unrecognized_regions=[],
                    preprocess_steps=[],
                    warnings=["Page already has an OCR layer; pass replace_existing_ocr=True to rebuild in a new copy."],
                )
            )
            emit_progress(progress_cb, step + 1, total, "ocr")
            continue

        # Render page via PDFium under PDFIUM_LOCK, then release lock before CPU-bound OCR!
        with PDFIUM_LOCK, pdfium.PdfDocument(data) as pdf_doc:
            page = pdf_doc[pm.page_index]
            pw, ph = page.get_size()
            scale = OCR_DPI / 72.0
            longest = max(pw, ph) * scale
            if longest > MAX_OCR_PIXELS:
                scale = scale * (MAX_OCR_PIXELS / longest)
            bmp = page.render(scale=scale, draw_annots=False)
            try:
                pil_img = bmp.to_pil().convert("RGB").copy()
            finally:
                bmp.close()

        page_res = ocr_image_region(
            pil_img,
            file_sha256=file_sha,
            page_index=pm.page_index,
            options=opts,
            region=opts.region,
            dpi=scale * 72.0,
        )
        page_res.had_existing_ocr_layer = has_existing_ocr
        results.append(page_res)
        emit_progress(progress_cb, step + 1, total, "ocr")

    used_engines = sorted({r.engine for r in results if r.engine and r.engine != "native"})
    reported_engine = used_engines[0] if len(used_engines) == 1 else (",".join(used_engines) if used_engines else resolve_ocr_backend(opts.backend, onnx_model_path=opts.onnx_model_path))
    return {
        "fileSha256": file_sha,
        "pageCount": doc_model.page_count,
        "engine": reported_engine,
        "enginesUsed": used_engines,
        "pages": results,
    }


def create_searchable_pdf(
    source_path: str,
    output_path: str,
    *,
    options: OcrOptions | None = None,
    progress_cb: ProgressCallback = None,
    cancel: CancelToken = None,
) -> dict[str, Any]:
    """Create a NEW searchable PDF copy preserving original appearance with an invisible OCR layer."""
    src = Path(source_path).resolve()
    dst = Path(output_path).resolve()
    if src == dst or dst.exists():
        raise DocumentIntelligenceError("OUTPUT_COLLISION", "Output searchable PDF path must be a new non-existing file.")

    data, orig_sha = read_pdf_snapshot(str(src), operation="Searchable PDF creation")
    ocr_run = ocr_pdf(str(src), options=options, progress_cb=progress_cb, cancel=cancel)
    by_idx = {p.page_index: p for p in ocr_run["pages"]}

    reader = pypdf.PdfReader(BytesIO(data), strict=False)
    writer = pypdf.PdfWriter()
    pages_ocrd = 0

    for idx, page in enumerate(reader.pages):
        check_cancelled(cancel, f"writing_searchable_page_{idx + 1}")
        out_page = writer.add_page(page)
        pr = by_idx.get(idx)
        if pr is not None and not pr.skipped_native_text and pr.words:
            mb = out_page.mediabox
            cb = out_page.cropbox if out_page.cropbox is not None else mb
            rot = int(out_page.rotation or 0) % 360
            geom = PageGeom(crop=(float(cb.left), float(cb.bottom), float(cb.right), float(cb.top)), rotate=rot)

            # Build invisible render-mode-3 overlay page matching MediaBox
            overlay_buf = BytesIO()
            c = rl_canvas.Canvas(overlay_buf, pagesize=(float(mb.width), float(mb.height)))
            for w in pr.words:
                ux0, uy0 = visual_to_user(geom, w.box.x0, w.box.y1)
                ux1, uy1 = visual_to_user(geom, w.box.x1, w.box.y0)
                font_size = max(4.0, min(72.0, abs(uy1 - uy0) * 0.85))
                txt_obj = c.beginText(min(ux0, ux1) - float(mb.left), min(uy0, uy1) - float(mb.bottom))
                txt_obj.setTextRenderMode(3)  # Invisible, preserves original raster appearance
                txt_obj.setFont("Helvetica", font_size)
                txt_obj.textOut(w.text)
                c.drawText(txt_obj)
            c.showPage()
            c.save()

            overlay_page = pypdf.PdfReader(BytesIO(overlay_buf.getvalue())).pages[0]
            out_page.merge_page(overlay_page)
            out_page[NameObject("/WPT_SearchableCopy")] = NameObject("/tesseract")
            pages_ocrd += 1

    dst.parent.mkdir(parents=True, exist_ok=True)
    out_buf = BytesIO()
    writer.write(out_buf)
    out_bytes = out_buf.getvalue()
    with open(dst, "xb") as fh:
        fh.write(out_bytes)

    return {
        "sourceSha256": orig_sha,
        "outputPath": str(dst),
        "outputSha256": sha256(out_bytes).hexdigest(),
        "pagesProcessed": len(reader.pages),
        "pagesWithNewOcrLayer": pages_ocrd,
        "ocrResults": [p.to_dict() for p in ocr_run["pages"]],
    }


def export_ocr_text(ocr_run: dict[str, Any]) -> str:
    """Export OCR-only text with clear page boundaries and confidence metadata."""
    chunks: list[str] = []
    for pr in ocr_run["pages"]:
        header = f"--- Page {pr.page_number} (engine={pr.engine}, confidence={pr.page_confidence:.1f}) ---"
        chunks.append(header + "\n" + pr.text)
    return "\n\n".join(chunks)


def ocr_batch(
    paths: list[str],
    *,
    options: OcrOptions | None = None,
    progress_cb: ProgressCallback = None,
    cancel: CancelToken = None,
) -> list[dict[str, Any]]:
    """Run local OCR across multiple documents with per-document failure isolation."""
    outputs: list[dict[str, Any]] = []
    for idx, p in enumerate(paths):
        check_cancelled(cancel, f"batch_ocr_doc_{idx + 1}")
        try:
            res = ocr_pdf(p, options=options, cancel=cancel)
            outputs.append({"ok": True, "fileSha256": res["fileSha256"], "pageCount": res["pageCount"], "pages": [pr.to_dict() for pr in res["pages"]]})
        except DocumentIntelligenceError as exc:
            outputs.append({"ok": False, "code": exc.code, "error": exc.message})
        emit_progress(progress_cb, idx + 1, len(paths), "batch_ocr")
    return outputs
