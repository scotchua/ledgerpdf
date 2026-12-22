"""Shared guards, atomic publishing, page-range parsing, and accounting fixtures."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from io import BytesIO
import math
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterator

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageChops, ImageDraw
import pypdfium2 as pdfium
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .. import binder as binder_mod
from .. import session_store
from ..edit_copy_io import publish_new_pdf
from ..pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

MAX_PRODUCTION_PAGES = 10_000
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_AUTHORIZED_INPUTS: ContextVar[dict[str, str] | None] = ContextVar("ledgerpdf_authorized_inputs", default=None)
_APPROVED_OUTPUT_ROOTS: ContextVar[tuple[str, ...] | None] = ContextVar("ledgerpdf_approved_output_roots", default=None)


class ProductionRefusal(ValueError):
    """Structured refusal raised when a production operation cannot proceed safely."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"PRODUCTION_{code}: {message}")


def require_absolute_path(raw: str | Path, *, label: str = "Path") -> str:
    """Refuse empty, NUL-containing, or relative paths across every engine boundary (S1/S2/S8)."""
    s = str(raw) if raw is not None else ""
    if not s or "\x00" in s:
        raise ProductionRefusal("INVALID_PATH", f"{label} is empty or contains NUL bytes.")
    if not os.path.isabs(s):
        raise ProductionRefusal("RELATIVE_PATH", f"{label} must be an absolute path: {s!r}")
    return s


def _canonical_root(raw: str | Path) -> str:
    abs_p = require_absolute_path(raw, label="Approved root")
    return os.path.realpath(abs_p)


def _is_inside_roots(canonical: str, roots: tuple[str, ...]) -> bool:
    for root in roots:
        try:
            if os.path.commonpath([root, canonical]) == root:
                return True
        except ValueError:
            continue
    return False


@contextmanager
def production_io_context(
    authorized_inputs: dict[str, str] | None = None,
    approved_output_roots: list[str] | tuple[str, ...] | None = None,
) -> Iterator[None]:
    """Bind the exact allowlist of (realpath -> sha256) inputs and approved output roots."""
    norm_inputs: dict[str, str] | None = None
    if authorized_inputs is not None:
        norm_inputs = {}
        for k, v in authorized_inputs.items():
            abs_k = require_absolute_path(k, label="Authorized input")
            digest = str(v or "")
            if not _SHA256_RE.fullmatch(digest):
                raise ProductionRefusal("MISSING_HASH", f"Authorized input has missing or invalid SHA-256: {Path(abs_k).name}")
            norm_inputs[os.path.realpath(abs_k)] = digest.lower()
    norm_roots: tuple[str, ...] | None = None
    if approved_output_roots is not None:
        norm_roots = tuple(_canonical_root(r) for r in approved_output_roots if r)
    tok_in = _AUTHORIZED_INPUTS.set(norm_inputs)
    tok_out = _APPROVED_OUTPUT_ROOTS.set(norm_roots)
    try:
        yield
    finally:
        _AUTHORIZED_INPUTS.reset(tok_in)
        _APPROVED_OUTPUT_ROOTS.reset(tok_out)


def authorize_generated_file(canonical_path: str | Path, digest: str) -> None:
    """Register a newly published intermediate/output file in the active authorized_inputs map."""
    active = _AUTHORIZED_INPUTS.get()
    if active is None:
        return
    if not _SHA256_RE.fullmatch(str(digest or "")):
        return
    active[os.path.realpath(str(canonical_path))] = digest.lower()


@contextmanager
def temporary_output_root(temp_dir: str | Path) -> Iterator[None]:
    """Temporarily allow writing inside a private engine-owned TemporaryDirectory."""
    current = _APPROVED_OUTPUT_ROOTS.get()
    if current is None:
        yield
        return
    extra = os.path.realpath(require_absolute_path(temp_dir, label="Temporary output folder"))
    tok = _APPROVED_OUTPUT_ROOTS.set((*current, extra))
    try:
        yield
    finally:
        _APPROVED_OUTPUT_ROOTS.reset(tok)


def read_authorized_file_bytes(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    is_pdf: bool = False,
    operation: str = "Production operation",
) -> tuple[bytes, str]:
    """Single-read, symlink-safe, allowlist- and hash-verified file reader (S1/S2/S8).

    Reads the file bytes ONCE via O_NOFOLLOW, checks fstat stability, checks the
    exact realpath against `_AUTHORIZED_INPUTS` (when active), and verifies the
    SHA-256 of the exact bytes returned against both the allowlist and `expected_sha256`.
    """
    raw = require_absolute_path(path, label="Input path")
    if is_pdf and Path(raw).suffix.lower() != ".pdf":
        raise ProductionRefusal("UNSUPPORTED_PDF", "Choose a PDF file with a .pdf extension.")

    active_inputs = _AUTHORIZED_INPUTS.get()
    norm_raw = os.path.normpath(raw)
    canon = os.path.realpath(norm_raw)
    if active_inputs is not None:
        if canon not in active_inputs:
            raise ProductionRefusal("UNAUTHORIZED_INPUT", f"Refusing to open input not on authorized list: {Path(raw).name}")
        # Refuse symlink redirects anywhere in the input path when allowlist is active
        if os.path.islink(norm_raw) or os.path.realpath(os.path.dirname(norm_raw)) != os.path.dirname(canon):
            raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing symlinked input path: {Path(raw).name}")

    if expected_sha256 is not None and not _SHA256_RE.fullmatch(str(expected_sha256)):
        raise ProductionRefusal("INVALID_HASH", "Expected SHA-256 must be a 64-character hex string.")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(canon, flags)
    except OSError:
        raise ProductionRefusal("SOURCE_UNAVAILABLE", f"Source file is unavailable or is a symlink: {Path(raw).name}") from None

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ProductionRefusal("UNSUPPORTED_INPUT", f"Choose a regular file: {Path(raw).name}")
        if before.st_size > MAX_SOURCE_BYTES:
            raise ProductionRefusal("UNSUPPORTED_PDF" if is_pdf else "FILE_TOO_LARGE", f"{operation} supports files up to 128 MiB.")
        data = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
        if (
            len(data) != before.st_size
            or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            raise ProductionRefusal("SOURCE_CHANGED", "The file changed while it was being read. Select it again.")

    if is_pdf and b"%PDF-" not in data[:1024]:
        raise ProductionRefusal("UNSUPPORTED_PDF", "The selected file has no PDF header.")

    digest = sha256(data).hexdigest()
    if active_inputs is not None:
        listed = active_inputs.get(canon)
        if not listed or digest != listed.lower():
            raise ProductionRefusal("SOURCE_CHANGED", f"Input file bytes do not match authorized SHA-256: {Path(raw).name}")
    if expected_sha256 is not None and digest != expected_sha256.lower():
        raise ProductionRefusal("SOURCE_CHANGED", "Source PDF changed since preview. Refresh and try again.")
    return data, digest


def read_snapshot(path: str | Path, *, expected_sha256: str | None = None, operation: str = "Production operation") -> tuple[bytes, str]:
    """Read bounded PDF bytes and assert authorization and exact SHA-256 currency."""
    return read_authorized_file_bytes(path, expected_sha256=expected_sha256, is_pdf=True, operation=operation)


def safe_output_dir(raw_dir: str | Path, *, create: bool = True, allow_existing_symlink: bool = False) -> Path:
    """Resolve an output directory in full, refusing escaping and dangling symlinks (S2)."""
    raw = require_absolute_path(raw_dir, label="Output folder")
    norm = os.path.normpath(raw)
    roots = _APPROVED_OUTPUT_ROOTS.get()

    # Walk downward from root checking every existing component for dangling symlinks
    drive, tail = os.path.splitdrive(norm)
    parts = [p for p in tail.split(os.sep) if p and p != "."]
    if any(p == ".." for p in parts):
        raise ProductionRefusal("PATH_TRAVERSAL", f"Output folder cannot contain traversal segments: {raw!r}")

    cur = drive + os.sep
    idx = 0
    while idx < len(parts):
        nxt = os.path.join(cur, parts[idx])
        if os.path.islink(nxt):
            # Refuse dangling symlinks ALWAYS
            if not os.path.exists(nxt):
                raise ProductionRefusal("SYMLINK_REFUSED", f"Output folder contains a dangling symlink: {parts[idx]}")
            is_last = idx == len(parts) - 1
            if is_last and not allow_existing_symlink:
                raise ProductionRefusal("SYMLINK_REFUSED", f"Output folder cannot be a symlink: {parts[idx]}")
            resolved = os.path.realpath(nxt)
            if not os.path.isdir(resolved):
                raise ProductionRefusal("INVALID_OUTPUT", f"Output folder symlink does not point to a directory: {parts[idx]}")
            cur = resolved
            idx += 1
            continue
        if not os.path.lexists(nxt):
            break
        if not os.path.isdir(nxt):
            raise ProductionRefusal("INVALID_OUTPUT", f"Output path component is not a directory: {parts[idx]}")
        cur = nxt
        idx += 1

    # Verify the existing ancestor resolves inside approved roots before creating anything
    existing_canon = os.path.realpath(cur)
    if roots is not None and idx == len(parts) and not _is_inside_roots(existing_canon, roots):
        raise ProductionRefusal("OUTPUT_OUTSIDE_ROOT", "Output folder is outside approved roots.")

    cur_canon = existing_canon
    for part in parts[idx:]:
        candidate = os.path.join(cur_canon, part)
        if os.path.islink(candidate):
            raise ProductionRefusal("SYMLINK_REFUSED", f"Output subfolder cannot be a symlink: {part}")
        if roots is not None and not _is_inside_roots(candidate, roots):
            raise ProductionRefusal("OUTPUT_OUTSIDE_ROOT", f"Output folder escapes approved roots: {part}")
        if create:
            try:
                os.mkdir(candidate)
            except FileExistsError:
                if os.path.islink(candidate) or not os.path.isdir(candidate):
                    raise ProductionRefusal("SYMLINK_REFUSED", f"Output subfolder is a symlink or non-directory: {part}") from None
            post = os.path.realpath(candidate)
            if post != candidate:
                raise ProductionRefusal("SYMLINK_REFUSED", f"Output subfolder resolved through unexpected symlink: {part}")
            if roots is not None and not _is_inside_roots(post, roots):
                raise ProductionRefusal("OUTPUT_OUTSIDE_ROOT", f"Output subfolder escapes approved roots: {part}")
            cur_canon = post
        else:
            cur_canon = candidate

    if roots is not None and not _is_inside_roots(cur_canon, roots):
        raise ProductionRefusal("OUTPUT_OUTSIDE_ROOT", "Output folder is outside approved roots.")
    return Path(cur_canon)


def safe_output_file(raw_path: str | Path, *, allow_existing_for_resume: bool = False, create_parent: bool = True) -> Path:
    """Validate an output file destination: absolute, no symlink/dangling link, inside approved roots (S2)."""
    raw = require_absolute_path(raw_path, label="Output path")
    norm = os.path.normpath(raw)
    name = os.path.basename(norm)
    if not name or name in (".", ".."):
        raise ProductionRefusal("INVALID_FILENAME", f"Invalid output filename: {name!r}")
    parent_dir = safe_output_dir(os.path.dirname(norm), create=create_parent, allow_existing_symlink=False)
    dest = parent_dir / name
    if os.path.islink(dest) or os.path.islink(norm):
        raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to write through symlink: {name}")
    roots = _APPROVED_OUTPUT_ROOTS.get()
    if roots is not None and not _is_inside_roots(str(dest), roots):
        raise ProductionRefusal("OUTPUT_OUTSIDE_ROOT", f"Output file is outside approved roots: {name}")
    if not allow_existing_for_resume and os.path.lexists(dest):
        raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {name}")
    return dest


def open_pdf_bytes(data: bytes, *, allow_encrypted: bool = False) -> pikepdf.Pdf:
    """Open PDF bytes strictly without silently repairing corrupted inputs."""
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except pikepdf.PasswordError:
        raise ProductionRefusal("ENCRYPTED_PDF", "Encrypted PDFs require an unlocked saved copy.") from None
    except pikepdf.PdfError as exc:
        raise ProductionRefusal("CORRUPT_PDF", f"PDF could not be parsed cleanly: {exc}") from None
    if pdf.is_encrypted and not allow_encrypted:
        pdf.close()
        raise ProductionRefusal("ENCRYPTED_PDF", "Encrypted PDFs require an unlocked saved copy.")
    if not 1 <= len(pdf.pages) <= MAX_PRODUCTION_PAGES:
        pdf.close()
        raise ProductionRefusal("PAGE_LIMIT", f"PDF must contain between 1 and {MAX_PRODUCTION_PAGES} pages.")
    return pdf


def validate_safe_filename(name: str, *, label: str = "filename") -> str:
    """Refuse empty names, path separators, drive prefixes, dot segments, and NUL bytes."""
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ProductionRefusal("INVALID_FILENAME", f"Invalid {label}.")
    if "/" in name or "\\" in name or ":" in name or name in (".", "..") or Path(name).name != name:
        raise ProductionRefusal("INVALID_FILENAME", f"{label} must be a plain filename without path segments: {name!r}")
    return name


def publish_new_bytes(output_path: str | Path, data: bytes) -> str:
    """Atomically write a brand-new non-PDF file (report, manifest, template, extracted attachment)."""
    import tempfile
    from ..edit_copy_io import _publish_exclusively

    destination = safe_output_file(output_path, allow_existing_for_resume=False, create_parent=True)
    fd, temporary = tempfile.mkstemp(prefix=".ledgerpdf-prod-", dir=destination.parent)
    published = False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_exclusively(temporary, destination)
        published = True
    except FileExistsError:
        raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {destination.name}") from None
    finally:
        try:
            Path(temporary).unlink(missing_ok=True)
        except OSError:
            if not published:
                raise
    authorize_generated_file(destination, sha256(data).hexdigest())
    return str(destination)


def _has_sig_field_recursive(pdf: pikepdf.Pdf) -> bool:
    """Walk /AcroForm /Fields -> /Kids AND page widgets' /Parent chains for /FT /Sig and non-null /V (A12, S9)."""
    acro = pdf.Root.get("/AcroForm")
    stack: list[tuple[Any, Any, bool, int]] = []
    if isinstance(acro, Dictionary):
        fields = acro.get("/Fields")
        if isinstance(fields, Array):
            stack.extend((f, None, False, 0) for f in fields)
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for a in annots:
                if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
                    stack.append((a, None, False, 0))
                    # S9: also walk /Parent chain upward in case signature is inline on parent and absent from /AcroForm /Fields
                    parent = a.get("/Parent")
                    p_seen: set[int | tuple[int, int]] = set()
                    p_depth = 0
                    eff_ft = a.get("/FT") if "/FT" in a else None
                    eff_has_v = ("/V" in a and a.get("/V") is not None)
                    while isinstance(parent, Dictionary) and p_depth < 64:
                        pkey = parent.objgen if parent.objgen != (0, 0) else id(parent)
                        if pkey in p_seen:
                            return True
                        p_seen.add(pkey)
                        if eff_ft is None and "/FT" in parent:
                            eff_ft = parent.get("/FT")
                        if not eff_has_v and "/V" in parent and parent.get("/V") is not None:
                            eff_has_v = True
                        if eff_ft == Name("/Sig") and eff_has_v:
                            return True
                        parent = parent.get("/Parent")
                        p_depth += 1
                    if p_depth >= 64:
                        return True

    visited: set[tuple[tuple[int, int] | int, str, bool]] = set()
    seen = 0
    while stack:
        node, inh_ft, inh_has_v, depth = stack.pop()
        if depth > 64:
            return True
        if not isinstance(node, Dictionary):
            continue
        seen += 1
        if seen > 10_000:
            return True
        ft = node.get("/FT") if "/FT" in node else inh_ft
        if "/V" in node:
            has_v = node.get("/V") is not None
        else:
            has_v = inh_has_v
        key = (node.objgen if node.objgen != (0, 0) else id(node), str(ft) if ft is not None else "", has_v)
        if key in visited:
            continue
        visited.add(key)
        if ft == Name("/Sig") and has_v:
            return True
        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for kid in kids:
                stack.append((kid, ft, has_v, depth + 1))
    return False


def detect_signatures(pdf: pikepdf.Pdf) -> dict[str, Any]:
    """Detect digital signatures across pdfa_export._is_signed, full /AcroForm tree, widgets, /Perms, and objects."""
    from ..pdfa_export import _is_signed as pdfa_is_signed

    has_perms = "/Perms" in pdf.Root
    sig_count = 0
    acro = pdf.Root.get("/AcroForm")
    sig_flags = int(acro.get("/SigFlags", 0)) if isinstance(acro, Dictionary) and isinstance(acro.get("/SigFlags"), int) else 0
    for obj in pdf.objects:
        try:
            if isinstance(obj, Dictionary):
                if obj.get("/Type") == Name("/Sig") or "/ByteRange" in obj:
                    sig_count += 1
        except Exception:
            continue
    field_signed = bool(pdfa_is_signed(pdf) or _has_sig_field_recursive(pdf))
    signed = bool(has_perms or sig_flags > 0 or sig_count > 0 or field_signed)
    return {
        "signed": signed,
        "signatureObjectCount": sig_count,
        "hasPerms": has_perms,
        "sigFlags": sig_flags,
        "signedFieldFound": field_signed,
    }


def refuse_if_signed(pdf: pikepdf.Pdf, operation: str) -> None:
    sig_info = detect_signatures(pdf)
    if sig_info["signed"]:
        raise ProductionRefusal(
            "SIGNED_PDF",
            f"Cannot perform {operation} on a digitally signed PDF without invalidating its signatures.",
        )


def detect_form_widgets(pdf: pikepdf.Pdf) -> int:
    """Count AcroForm fields/widgets in a PDF."""
    count = 0
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not annots:
            continue
        for a in annots:
            if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
                count += 1
    return count


def has_embedded_session(pdf: pikepdf.Pdf) -> bool:
    """Return True when the PDF carries a LedgerPDF embedded working session."""
    try:
        sess = session_store.read_session(pdf)
        return bool(sess and sess.get("session"))
    except Exception:
        return False


def read_embedded_session_info(pdf: pikepdf.Pdf) -> dict[str, Any] | None:
    try:
        return session_store.read_session(pdf)
    except Exception:
        return None


def parse_page_ranges(spec: str | list[int] | None, page_count: int) -> list[int]:
    """Parse 1-based page-range strings like '1-3, 5, 8-10' into sorted unique 0-based indices."""
    if spec is None or (isinstance(spec, str) and not spec.strip()) or spec == "all":
        return list(range(page_count))
    if isinstance(spec, list):
        out: set[int] = set()
        for item in spec:
            if isinstance(item, bool) or not isinstance(item, int):
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Invalid page number: {item!r}")
            if not 1 <= item <= page_count:
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Page {item} is out of range (1..{page_count}).")
            out.add(item - 1)
        return sorted(out)
    if not isinstance(spec, str):
        raise ProductionRefusal("INVALID_PAGE_RANGE", "Page range must be a string or list of 1-based page numbers.")
    result: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                lo, hi = int(bounds[0].strip()), int(bounds[1].strip())
            except ValueError:
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Invalid range token: {token!r}") from None
            if lo < 1 or hi > page_count or lo > hi:
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Range {token!r} out of bounds (1..{page_count}).")
            result.update(range(lo - 1, hi))
        else:
            try:
                n = int(token)
            except ValueError:
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Invalid page number: {token!r}") from None
            if not 1 <= n <= page_count:
                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Page {n} out of range (1..{page_count}).")
            result.add(n - 1)
    if not result:
        raise ProductionRefusal("INVALID_PAGE_RANGE", "Page range matched zero pages.")
    return sorted(result)


def effective_box(page: pikepdf.Page, key: str = "/CropBox") -> list[float]:
    """Return inherited [x0, y0, x1, y1] normalized box falling back to /MediaBox."""
    val = page.obj.get(key)
    if val is None and key != "/MediaBox":
        val = page.obj.get("/MediaBox")
    if val is None:
        return [0.0, 0.0, 612.0, 792.0]
    coords = [float(x) for x in val]
    return [min(coords[0], coords[2]), min(coords[1], coords[3]), max(coords[0], coords[2]), max(coords[1], coords[3])]


def effective_rotate(page: pikepdf.Page) -> int:
    try:
        return int(page.obj.get("/Rotate", 0)) % 360
    except Exception:
        return 0


def render_page_rgb(pdf_bytes: bytes, page_index: int, *, dpi: float = 120.0) -> Image.Image:
    """Render one page via pypdfium2 to an RGB PIL image."""
    scale = dpi / 72.0
    with pdfium.PdfDocument(pdf_bytes) as doc:
        page = doc[page_index]
        try:
            bitmap = page.render(scale=scale)
            return bitmap.to_pil().convert("RGB")
        finally:
            page.close()


def extract_page_text(pdf_bytes: bytes, page_index: int, *, max_chars: int = 200_000) -> str:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        page = doc[page_index]
        tp = page.get_textpage()
        try:
            count = tp.count_chars()
            if count <= 0:
                return ""
            return tp.get_text_range(0, min(count, max_chars))
        finally:
            tp.close()
            page.close()


def extract_all_text(pdf_bytes: bytes) -> list[str]:
    out: list[str] = []
    with pdfium.PdfDocument(pdf_bytes) as doc:
        for i in range(len(doc)):
            page = doc[i]
            tp = page.get_textpage()
            try:
                count = tp.count_chars()
                out.append(tp.get_text_range(0, min(count, 200_000)) if count > 0 else "")
            finally:
                tp.close()
                page.close()
    return out


def compute_image_similarity(img_a: Image.Image, img_b: Image.Image) -> dict[str, Any]:
    """Compute RMSE, PSNR, and fraction of differing pixels between two RGB images."""
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size, Image.Resampling.BILINEAR)
    arr_a = np.asarray(a, dtype=np.float32)
    arr_b = np.asarray(b, dtype=np.float32)
    diff = np.abs(arr_a - arr_b)
    mse = float(np.mean((arr_a - arr_b) ** 2))
    rmse = math.sqrt(mse)
    psnr = float("inf") if mse == 0.0 else 20.0 * math.log10(255.0 / rmse)
    pct_diff = float(np.mean(np.max(diff, axis=2) > 4.0) * 100.0)
    return {
        "mse": round(mse, 4),
        "rmse": round(rmse, 4),
        "psnrDb": None if math.isinf(psnr) else round(psnr, 2),
        "identical": mse == 0.0,
        "percentPixelsDiffGt4": round(pct_diff, 4),
    }


def save_pdf_bytes(pdf: pikepdf.Pdf, *, object_streams: bool = True, compress_streams: bool = True, linearize: bool = False, deterministic: bool = True) -> bytes:
    """Serialize a pikepdf.Pdf into bytes with explicit stream/object-stream control."""
    buf = BytesIO()
    obj_mode = pikepdf.ObjectStreamMode.generate if object_streams else pikepdf.ObjectStreamMode.disable
    pdf.save(
        buf,
        compress_streams=compress_streams,
        object_stream_mode=obj_mode,
        linearize=linearize,
        deterministic_id=deterministic,
    )
    return buf.getvalue()


def publish_output_pdf(output_path: str | Path, data: bytes, *, expected_source_path: str | Path | None = None, expected_source_sha256: str | None = None) -> dict[str, Any]:
    """Atomically publish a brand-new PDF while enforcing safe output paths and source currency."""
    destination = safe_output_file(output_path, allow_existing_for_resume=False, create_parent=True)

    def _check_source() -> None:
        if expected_source_path is not None and expected_source_sha256 is not None:
            _, cur = read_authorized_file_bytes(str(expected_source_path), is_pdf=True, operation="Re-verify source before publish")
            if cur != expected_source_sha256.lower():
                raise ProductionRefusal("SOURCE_CHANGED", "Source PDF changed during processing; refusing to publish.")

    try:
        dest = publish_new_pdf(str(destination), data, before_publish=_check_source if expected_source_path else None)
    except FileExistsError:
        raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {destination.name}") from None
    out_sha = sha256(data).hexdigest()
    authorize_generated_file(dest, out_sha)
    return {"outputPath": dest, "outputSha256": out_sha, "outputBytes": len(data)}


def build_accounting_regression_binder(output_dir: str | Path) -> dict[str, Any]:
    """Create the permanent synthetic 11-item accounting regression binder fixture.

    Contains:
    1. Two identical $8,175.00 amounts tied to different evidence.
    2. An unresolved $250.00 discrepancy.
    3. A resolved discrepancy with reviewer initials and explanation.
    4. A negative amount in parentheses: (1,250.00).
    5. A negative amount with trailing minus: 475.25-.
    6. A negative amount with CR notation: 310.00 CR.
    7. Duplicated source filenames (two distinct sources both named `schedule.pdf`).
    8. A multipage financial statement (Income Statement + Balance Sheet).
    9. An editable calculator tape.
    10. A reviewer comment and reply (native `/Text` annotations).
    11. A rotated scanned receipt page (90° rotation, image-only).
    """
    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dir_a = out_dir / "src_a"
    dir_b = out_dir / "src_b"
    dir_a.mkdir(exist_ok=True)
    dir_b.mkdir(exist_ok=True)
    src_a = dir_a / "schedule.pdf"
    src_b = dir_b / "schedule.pdf"

    # Source A: 2-page financial statement with all required accounting amounts
    ca = canvas.Canvas(str(src_a), pagesize=letter, invariant=1)
    ca.setFont("Helvetica-Bold", 14)
    ca.drawString(54, 738, "Synthetic Operating Corp — Financial Statements (FY2025)")
    ca.setFont("Helvetica", 10)
    rows_p1 = [
        "Balance Sheet — December 31, 2025",
        "Cash — Operating Account (Ev-A)            $8,175.00",
        "Cash — Payroll Escrow    (Ev-B)            $8,175.00",
        "Accounts Receivable Allowance              (1,250.00)",
        "Accrued Rebate Adjustment                     475.25-",
        "Customer Credit Balance                       310.00 CR",
        "Unresolved Footing Variance                   250.00",
        "Resolved Rounding Variance                     12.00",
        "Total Assets                              $15,147.75",
    ]
    y = 706
    for row in rows_p1:
        ca.drawString(54, y, row)
        y -= 18
    ca.showPage()
    ca.setFont("Helvetica-Bold", 12)
    ca.drawString(54, 738, "Income Statement — Year Ended December 31, 2025")
    ca.setFont("Helvetica", 10)
    rows_p2 = [
        "Consulting Revenue                        $92,400.00",
        "Operating Expenses                        (68,150.00)",
        "Net Income                                $24,250.00",
    ]
    y = 706
    for row in rows_p2:
        ca.drawString(54, y, row)
        y -= 18
    ca.showPage()
    ca.save()

    # Source B: duplicate filename `schedule.pdf` containing a rotated scanned receipt image
    img = Image.new("RGB", (600, 320), (247, 245, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((18, 18, 582, 302), outline=(40, 40, 40), width=3)
    draw.text((42, 48), "SCANNED RECEIPT #9041 — SYNTHETIC", fill=(10, 10, 10))
    draw.text((42, 92), "Vendor: Office Supply Co.", fill=(20, 20, 20))
    draw.text((42, 132), "Amount: $8,175.00   (Check #1042)", fill=(20, 20, 20))
    draw.text((42, 172), "Adjustment: -250.00   Pending Review", fill=(20, 20, 20))
    buf = BytesIO()
    img.save(buf, format="PNG")
    cb = canvas.Canvas(str(src_b), pagesize=letter, invariant=1)
    cb.drawImage(ImageReader(BytesIO(buf.getvalue())), 54, 240, width=504, height=268)
    cb.showPage()
    cb.save()
    with pikepdf.open(str(src_b), allow_overwriting_input=True) as pb:
        pb.pages[0].obj[Name("/Rotate")] = 90
        pb.save(str(src_b))

    sha_a = sha256(src_a.read_bytes()).hexdigest()
    sha_b = sha256(src_b.read_bytes()).hexdigest()
    st_a = os.stat(src_a)
    st_b = os.stat(src_b)
    now = "2026-12-22T10:00:00.000Z"

    pages = [
        {"id": "pg_0", "source": "SA", "index": 0, "rotate": 0, "w": 612, "h": 792},
        {"id": "pg_1", "source": "SA", "index": 1, "rotate": 0, "w": 612, "h": 792},
        {"id": "pg_2", "source": "SB", "index": 0, "rotate": 0, "w": 792, "h": 612},
    ]
    session = {
        "formatVersion": 15,
        "sources": [
            {
                "id": "SA", "path": str(src_a), "name": "schedule.pdf", "nPages": 2, "kind": "pdf",
                "fingerprint": {"sha256": sha_a, "size": int(st_a.st_size), "mtime_ns": int(st_a.st_mtime_ns)},
                "outline": [],
            },
            {
                "id": "SB", "path": str(src_b), "name": "schedule.pdf", "nPages": 1, "kind": "pdf",
                "fingerprint": {"sha256": sha_b, "size": int(st_b.st_size), "mtime_ns": int(st_b.st_mtime_ns)},
                "outline": [],
            },
        ],
        "pages": pages,
        "seq": 40,
        "bookmarks": [
            {"id": "bm_bs", "page": "pg_0", "title": "Balance Sheet", "depth": 0},
            {"id": "bm_is", "page": "pg_1", "title": "Income Statement", "depth": 0},
            {"id": "bm_rc", "page": "pg_2", "title": "Scanned Receipt (Rotated)", "depth": 0},
        ],
        "marks": [
            {"id": "mk_ev_a", "page": "pg_0", "kind": "tick", "nx": 0.78, "ny": 0.14, "size": 24, "note": "Ev-A bank statement", "created": now},
            {"id": "mk_ev_b", "page": "pg_0", "kind": "tick", "nx": 0.78, "ny": 0.17, "size": 24, "note": "Ev-B payroll escrow", "created": now},
        ],
        "tapes": [
            {
                "id": "tp_cash", "page": "pg_0", "nx": 0.62, "ny": 0.55, "title": "Cash & Variance Tie",
                "entries": [
                    {"value": 8175.00, "op": "+", "note": "Ev-A"},
                    {"value": 8175.00, "op": "+", "note": "Ev-B"},
                    {"value": -1250.00, "op": "+", "note": "AR allowance"},
                ],
                "footing": {"expectedCents": 1510000, "toleranceCents": 0},
                "created": now,
            }
        ],
        "footingExceptions": [
            {
                "id": "fx_open_250", "page": "pg_0", "actor": "human",
                "detail": "Unresolved $250.00 discrepancy on Balance Sheet",
                "tapeId": "tp_cash", "created": now, "followUps": [],
            },
            {
                "id": "fx_resolved_12", "page": "pg_0", "actor": "human",
                "detail": "Resolved $12.00 rounding discrepancy",
                "created": now, "followUps": [],
                "disposition": {
                    "decision": "resolved", "reason": "Confirmed rounding to prior workpaper schedule",
                    "by": "SE", "at": now, "actor": "human",
                },
            },
        ],
        "statuses": {
            "pg_0": {"status": "reviewed", "by": "SE", "at": now},
        },
    }

    binder_path = out_dir / "accounting-regression-binder.pdf"
    binder_mod.export_binder({
        "sources": {"SA": str(src_a), "SB": str(src_b)},
        "pages": pages,
        "bookmarks": [
            {"title": "Balance Sheet", "page": "pg_0", "children": []},
            {"title": "Income Statement", "page": "pg_1", "children": []},
            {"title": "Scanned Receipt (Rotated)", "page": "pg_2", "children": []},
        ],
        "annotations": [
            {"kind": "tick", "page": "pg_0", "nx": 0.78, "ny": 0.14, "size": 24, "author": "SE"},
            {"kind": "tape", "page": "pg_0", "nx": 0.62, "ny": 0.55, "lines": ["Cash & Variance Tie", "+ 8,175.00", "+ 8,175.00", "+ -1,250.00", "= 15,100.00"], "tape": session["tapes"][0]},
        ],
        "links": [],
        "flatten": False,
        "session": session,
        "output": str(binder_path),
    })

    # Add native reviewer comment + reply annotations on page 0 without stripping session
    with pikepdf.open(str(binder_path), allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        annots = p0.obj.get("/Annots")
        if annots is None:
            annots = Array()
            p0.obj[Name("/Annots")] = annots
        parent_note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([500, 650, 524, 674]),
            Contents=pikepdf.String("Reviewer comment: Verify $250.00 variance before release."),
            T=pikepdf.String("SE"),
            NM=pikepdf.String("lpdf-rev-comment-1"),
            Open=False,
        ))
        reply_note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([500, 650, 524, 674]),
            Contents=pikepdf.String("Reply: Follow-up scheduled with controller."),
            T=pikepdf.String("AB"),
            NM=pikepdf.String("lpdf-rev-reply-1"),
            IRT=parent_note,
            RT=Name("/R"),
            Open=False,
        ))
        annots.append(parent_note)
        annots.append(reply_note)
        pdf.save(str(binder_path))

    return {
        "binderPath": str(binder_path),
        "binderSha256": sha256(binder_path.read_bytes()).hexdigest(),
        "sourceAPath": str(src_a),
        "sourceBPath": str(src_b),
        "expectedChecks": {
            "twoIdentical8175": 2,
            "openVarianceCents": 25000,
            "resolvedInitials": "SE",
            "parenNegative": "(1,250.00)",
            "trailingMinus": "475.25-",
            "crNotation": "310.00 CR",
            "duplicateSourceNames": True,
            "hasTape": True,
            "hasCommentReply": True,
            "rotatedReceiptPageIndex": 2,
        },
    }
