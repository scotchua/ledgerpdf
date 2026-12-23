"""Split an ordinary PDF or LedgerPDF binder by top-level bookmarks or every N pages.

Reuses page-copying, navigation remapping, page-label, snapshot, and binder-session
helpers from `extract_pages`, `extract_navigation`, `page_labels`, `pdf_snapshot`,
and `session_store`.

Guarantees:
- SP-1: One operation supports `mode="bookmarks"` and `mode="every_n"`.
- SP-2: Every output is verified page-for-page against the source (total page count,
  zero lost/repeated pages, exact extracted text via PDFium, exact rendered digest via PDFium).
- SP-3: Pages before the first bookmark get their own file; multiple bookmarks on the same
  page are merged with a warning; bookmarks with no local page destination are skipped with
  a warning; out-of-order bookmarks are sorted in ascending physical order with a warning.
- SP-4: Windows/macOS safe unique filenames, never overwrite existing files or dangling
  symlinks, and atomic all-or-nothing publication (all parts written or none).
- SP-5: Intra-part links and bookmarks are remapped and preserved; cross-part links and
  bookmarks are removed and disclosed in preview.
- SP-6: Signed and encrypted PDFs are refused; changed sources after preview are refused;
  LedgerPDF binder sessions are stripped with explicit preview warning and confirmation.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Any, Callable

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pypdfium2 as pdfium

from . import session_store
from .extract_navigation import (
    MAX_BOOKMARKS,
    MAX_DEPTH,
    MAX_TEXT,
    NavigationPlan,
    _outline_dest,
    _read_link,
    navigation_matches,
    read_navigation,
    write_navigation,
)
from .extract_pages import (
    BOXES,
    PAGE_CONTENT,
    PAGE_KEYS,
    _labels,
    _render_digest,
    _signature,
)
from .extract_resources import RESOURCE_TYPES, audit_resources, remove_private_resource_metadata
from .ocr_provenance import PAGE_MARKER, saved_ocr_backend
from .page_labels import write_page_labels
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

MAX_SPLIT_PAGES = 500
MAX_FILENAME_LEN = 100
_WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


class SplitRefusal(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class _TopBookmark:
    title: str
    page: int | None
    reason: str | None = None


def _snapshot(path: str, expected: str | None = None) -> tuple[bytes, str]:
    try:
        data, digest = read_pdf_snapshot(path, operation="Split PDF")
    except OSError:
        raise SplitRefusal("SPLIT_SOURCE_CHANGED", "The source PDF is no longer available.") from None
    except ValueError as exc:
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", str(exc)) from None
    if expected is not None and digest.lower() != expected.lower():
        raise SplitRefusal("SPLIT_SOURCE_CHANGED", "The source PDF changed after preview. Preview again before splitting.")
    return data, digest


def _open(data: bytes) -> pikepdf.Pdf:
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except pikepdf.PasswordError:
        raise SplitRefusal("SPLIT_ENCRYPTED_PDF", "Encrypted PDFs cannot be split. Decrypt a copy first.") from None
    except pikepdf.PdfError:
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", "Choose a readable, unencrypted PDF.") from None
    if pdf.is_encrypted:
        pdf.close()
        raise SplitRefusal("SPLIT_ENCRYPTED_PDF", "Encrypted PDFs cannot be split. Decrypt a copy first.")
    return pdf


def _has_signatures(pdf: pikepdf.Pdf) -> bool:
    if Name("/Perms") in pdf.Root:
        return True
    for obj in pdf.objects:
        if not isinstance(obj, (Dictionary, Stream)):
            continue
        if obj.get(Name("/Type")) == Name("/Sig") or Name("/ByteRange") in obj:
            return True
        if obj.get(Name("/Subtype")) == Name("/Widget") and obj.get(Name("/FT")) == Name("/Sig"):
            return True
    return False


def _has_binder_session(pdf: pikepdf.Pdf) -> bool:
    try:
        if Name("/WPT_Data") in pdf.Root or Name("/WPT_SourceData") in pdf.Root:
            return True
        saved = session_store.read_session(pdf)
        if saved.get("found"):
            return True
    except Exception:
        pass
    return False


def _preflight(pdf: pikepdf.Pdf) -> tuple[list[str], bool]:
    if not 1 <= len(pdf.pages) <= MAX_SPLIT_PAGES:
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", f"Choose a PDF with 1 to {MAX_SPLIT_PAGES} pages.")
    if _has_signatures(pdf):
        raise SplitRefusal("SPLIT_SIGNED_PDF", "Signed PDFs cannot be split without invalidating digital signatures.")
    if len({page.obj.objgen for page in pdf.pages}) != len(pdf.pages):
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", "This PDF reuses a page object and cannot be split reliably.")
    has_session = _has_binder_session(pdf)
    try:
        labels = _labels(pdf)
    except Exception:
        labels = [str(i + 1) for i in range(len(pdf.pages))]
    return labels, has_session


def _sanitize_slug(raw: str, fallback: str = "part") -> str:
    cleaned = "".join(
        " " if unicodedata.category(ch).startswith("C") else ch
        for ch in str(raw or "")
    )
    cleaned = _INVALID_FILENAME_CHARS.sub("_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = cleaned.replace(" ", "_")
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    if not cleaned:
        cleaned = fallback
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"
    return cleaned[:64].rstrip("_.") or fallback


def safe_part_filename(
    part_index: int,
    total_parts: int,
    title: str,
    used_lower: set[str],
    prefix: str = "",
) -> str:
    """Return a Windows- and macOS-safe unique `.pdf` filename bounded to 100 chars."""
    digits = max(2, len(str(max(1, total_parts))))
    idx_prefix = f"{part_index + 1:0{digits}d}_"
    user_prefix = f"{_sanitize_slug(prefix, '')}_" if prefix and prefix.strip() else ""
    base_prefix = f"{idx_prefix}{user_prefix}"
    max_slug = max(8, MAX_FILENAME_LEN - len(base_prefix) - 4)  # reserve ".pdf"
    slug = _sanitize_slug(title, f"part_{part_index + 1}")[:max_slug].rstrip("_.") or f"part_{part_index + 1}"
    candidate = f"{base_prefix}{slug}.pdf"
    n = 2
    while candidate.lower() in used_lower or candidate.split(".")[0].upper() in _WINDOWS_RESERVED:
        suffix = f"_{n}"
        trimmed = slug[: max(1, max_slug - len(suffix))].rstrip("_.") or "part"
        candidate = f"{base_prefix}{trimmed}{suffix}.pdf"
        n += 1
    used_lower.add(candidate.lower())
    return candidate


def _read_top_level_bookmarks(pdf: pikepdf.Pdf) -> list[_TopBookmark]:
    """Read raw top-level outline entries, preserving entries without page destinations."""
    root = pdf.Root.get(Name("/Outlines"))
    if root is None or not isinstance(root, Dictionary):
        return []
    first = root.get(Name("/First"))
    if first is None:
        return []

    source_pages = {page.obj.objgen: idx for idx, page in enumerate(pdf.pages)}
    all_selected = {i: i for i in range(len(pdf.pages))}
    items: list[_TopBookmark] = []
    seen: set[tuple[int, int]] = set()
    node = first
    while node is not None and isinstance(node, Dictionary):
        og = node.objgen
        if og != (0, 0):
            if og in seen or len(seen) >= MAX_BOOKMARKS:
                break
            seen.add(og)
        raw_title = node.get(Name("/Title"))
        title = str(raw_title).strip() if raw_title is not None else ""
        if not title:
            title = f"Bookmark {len(items) + 1}"
        if len(title) > MAX_TEXT:
            title = title[:MAX_TEXT]
        page_idx: int | None = None
        reason: str | None = None
        if Name("/Dest") not in node and Name("/A") not in node:
            reason = "no local page destination"
        else:
            try:
                class _Wrap:
                    def __init__(self, obj):
                        self.obj = obj
                dest = _outline_dest(_Wrap(node), source_pages, all_selected)
                if dest is None:
                    reason = "no local page destination"
                else:
                    page_idx = dest.page
            except Exception:
                reason = "no resolvable page destination"
        items.append(_TopBookmark(title=title, page=page_idx, reason=reason))
        nxt = node.get(Name("/Next"))
        if nxt is None or not isinstance(nxt, Dictionary):
            break
        node = nxt
    return items


def _plan_parts(
    pdf: pikepdf.Pdf,
    mode: str,
    pages_per_part: int | None,
    prefix: str,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    page_count = len(pdf.pages)
    warnings: list[str] = []
    skipped_bookmarks: list[dict[str, Any]] = []
    raw_specs: list[dict[str, Any]] = []

    if mode == "every_n":
        if type(pages_per_part) is not int or pages_per_part < 1:
            raise SplitRefusal("SPLIT_INVALID_OPTIONS", "Enter a positive whole number of pages per part.")
        if pages_per_part > page_count:
            raise SplitRefusal("SPLIT_INVALID_OPTIONS", f"Pages per part ({pages_per_part}) exceeds document page count ({page_count}).")
        for start in range(0, page_count, pages_per_part):
            end = min(page_count, start + pages_per_part)
            title = f"pages_{start + 1}-{end}" if end - start > 1 else f"page_{start + 1}"
            raw_specs.append({
                "title": title,
                "page_indices": list(range(start, end)),
                "merged_titles": [],
            })
    elif mode == "bookmarks":
        top = _read_top_level_bookmarks(pdf)
        if not top:
            raise SplitRefusal("SPLIT_NO_BOOKMARKS", "This PDF has no top-level bookmarks to split by.")
        valid: list[tuple[str, int]] = []
        for bm in top:
            if bm.page is None:
                skipped_bookmarks.append({"title": bm.title, "reason": bm.reason or "no page destination"})
                warnings.append(f"Skipped bookmark '{bm.title}' ({bm.reason or 'no page destination'}).")
            else:
                valid.append((bm.title, bm.page))
        if not valid:
            raise SplitRefusal("SPLIT_NO_BOOKMARKS", "None of the top-level bookmarks point to a page in this PDF.")

        # Detect out-of-order top-level bookmarks
        max_seen = -1
        for title, p_idx in valid:
            if p_idx < max_seen:
                warnings.append(
                    f"Out-of-order bookmark '{title}' (page {p_idx + 1}); bookmarks were sorted in ascending physical page order so every page appears once."
                )
            else:
                max_seen = p_idx

        # Merge multiple bookmarks pointing to the same physical page
        grouped: dict[int, list[str]] = {}
        for title, p_idx in valid:
            grouped.setdefault(p_idx, []).append(title)
        sorted_starts = sorted(grouped.keys())
        for start in sorted_starts:
            titles = grouped[start]
            if len(titles) > 1:
                warnings.append(
                    f"Merged {len(titles)} bookmarks pointing to page {start + 1} into one file: {', '.join(titles)}."
                )

        # Leading pages before first bookmark get their own file (SP-3)
        if sorted_starts[0] > 0:
            warnings.append(
                f"Pages 1–{sorted_starts[0]} appear before the first bookmark and will be saved as their own file."
            )
            raw_specs.append({
                "title": "front_matter",
                "page_indices": list(range(0, sorted_starts[0])),
                "merged_titles": [],
                "display_title": "Pages before first bookmark",
            })

        for i, start in enumerate(sorted_starts):
            end = sorted_starts[i + 1] if i + 1 < len(sorted_starts) else page_count
            titles = grouped[start]
            raw_specs.append({
                "title": titles[0],
                "display_title": titles[0],
                "page_indices": list(range(start, end)),
                "merged_titles": titles if len(titles) > 1 else [],
            })
    else:
        raise SplitRefusal("SPLIT_INVALID_OPTIONS", "Split mode must be 'bookmarks' or 'every_n'.")

    used_names: set[str] = set()
    parts: list[dict[str, Any]] = []
    total = len(raw_specs)
    for idx, spec in enumerate(raw_specs):
        filename = safe_part_filename(idx, total, spec["title"], used_names, prefix=prefix)
        indices = spec["page_indices"]
        range_disp = f"{indices[0] + 1}" if len(indices) == 1 else f"{indices[0] + 1}-{indices[-1] + 1}"
        parts.append({
            "part_index": idx,
            "filename": filename,
            "title": spec.get("display_title", spec["title"]),
            "merged_titles": spec["merged_titles"],
            "page_indices": indices,
            "page_range_display": range_disp,
        })
    return parts, warnings, skipped_bookmarks


def _extract_part_bytes_and_nav(
    pdf: pikepdf.Pdf,
    indices: list[int],
    labels: list[str],
    *,
    has_binder_session: bool,
) -> tuple[bytes, dict[str, int], NavigationPlan | None]:
    """Assemble one split part, keeping intra-part links/bookmarks and non-link annotations."""
    kept_links = 0
    omitted_links = 0
    kept_bookmarks = 0
    omitted_bookmarks = 0
    plan: NavigationPlan | None = None

    if not has_binder_session:
        try:
            plan = read_navigation(pdf, indices)
            kept_links = len(plan.links)
            omitted_links = plan.omitted_links
            kept_bookmarks = _count_bookmarks(plan.bookmarks)
            omitted_bookmarks = plan.omitted_bookmarks
        except ValueError:
            plan = None

    with pikepdf.Pdf.new() as out:
        selected_map = {src_i: out_i for out_i, src_i in enumerate(indices)}
        source_pages = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
        for out_i, src_i in enumerate(indices):
            original = pdf.pages[src_i].obj
            page = Dictionary(Type=Name.Page)
            for key in PAGE_CONTENT:
                if key in original:
                    page[key] = original[key]
            if PAGE_MARKER in original:
                estimate = Dictionary(Version=1)
                backend = saved_ocr_backend(original)
                if backend:
                    estimate.Backend = pikepdf.String(backend)
                page[PAGE_MARKER] = estimate
            out.pages.append(pikepdf.Page(pdf.make_indirect(page)))

        if pdf.Root.get("/WPT_Flattened") is True:
            out.Root["/WPT_Flattened"] = True
        if "/Lang" in pdf.Root:
            out.Root.Lang = pikepdf.String(str(pdf.Root.Lang))
        write_page_labels(out, labels)

        if plan is not None:
            write_navigation(out, plan)
        else:
            # Rebuild intra-part outline items from source outline if any
            kept_bm, omitted_bm = _write_filtered_outline(pdf, out, source_pages, selected_map)
            kept_bookmarks += kept_bm
            omitted_bookmarks += omitted_bm
            # Copy non-link annotations and remap intra-part link destinations
            # now that all output pages exist.
            k_links, o_links = _remap_copied_link_dests(pdf, out, indices, source_pages, selected_map)
            kept_links += k_links
            omitted_links += o_links

        session_store.strip_embedded_session(out)
        out.remove_unreferenced_resources()
        remove_private_resource_metadata(out)
        buf = BytesIO()
        out.save(buf, min_version=pdf.pdf_version, deterministic_id=True)
        if buf.tell() > MAX_SOURCE_BYTES:
            raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", "A split output part exceeds 128 MiB.")
        data = buf.getvalue()

    return data, {
        "kept_links": kept_links,
        "omitted_links": omitted_links,
        "kept_bookmarks": kept_bookmarks,
        "omitted_bookmarks": omitted_bookmarks,
    }, plan


def _count_bookmarks(nodes) -> int:
    total = 0
    for n in nodes:
        total += 1 + _count_bookmarks(n.children)
    return total


def _write_filtered_outline(
    src_pdf: pikepdf.Pdf,
    out_pdf: pikepdf.Pdf,
    source_pages: dict[tuple[int, int], int],
    selected_map: dict[int, int],
) -> tuple[int, int]:
    kept = 0
    omitted = 0

    def walk(items, depth: int) -> list[pikepdf.OutlineItem]:
        nonlocal kept, omitted
        if depth >= MAX_DEPTH:
            return []
        result: list[pikepdf.OutlineItem] = []
        for item in items:
            try:
                dest = _outline_dest(item, source_pages, selected_map)
            except Exception:
                dest = None
            children = walk(item.children, depth + 1)
            if dest is None:
                omitted += 1
                result.extend(children)
            else:
                kept += 1
                oi = pikepdf.OutlineItem(
                    str(item.title)[:MAX_TEXT],
                    Array([out_pdf.pages[dest.page].obj, Name(dest.mode), *dest.args]),
                )
                oi.children.extend(children)
                result.append(oi)
        return result

    try:
        with src_pdf.open_outline(max_depth=MAX_DEPTH + 1, strict=False) as src_outline:
            built = walk(src_outline.root, 0)
        if built:
            with out_pdf.open_outline(max_depth=MAX_DEPTH + 1, strict=True) as dst_outline:
                dst_outline.root.clear()
                dst_outline.root.extend(built)
    except Exception:
        pass
    return kept, omitted


def _remap_copied_link_dests(
    src_pdf: pikepdf.Pdf,
    out_pdf: pikepdf.Pdf,
    indices: list[int],
    source_pages: dict[tuple[int, int], int],
    selected_map: dict[int, int],
) -> tuple[int, int]:
    """Ensure copied Link annotations reference out_pdf pages, never source pages."""
    kept_links = 0
    omitted_links = 0
    for out_i, src_i in enumerate(indices):
        src_annots = src_pdf.pages[src_i].obj.get(Name("/Annots"), Array())
        if not isinstance(src_annots, Array):
            continue
        dst_page = out_pdf.pages[out_i].obj
        cleaned = Array()
        for annot in src_annots:
            if not isinstance(annot, Dictionary):
                continue
            if annot.get(Name("/Subtype")) != Name("/Link"):
                cleaned.append(out_pdf.copy_foreign(annot))
                continue
            try:
                lk = _read_link(annot, out_i, source_pages, selected_map)
            except ValueError:
                omitted_links += 1
                continue
            if lk is None:
                omitted_links += 1
                continue
            na = Dictionary(Type=Name("/Annot"), Subtype=Name("/Link"), P=dst_page)
            if Name("/Rect") in annot:
                na[Name("/Rect")] = Array([float(v) for v in annot[Name("/Rect")]])
            if lk.kind == "dest" and lk.destination is not None:
                na[Name("/Dest")] = Array([out_pdf.pages[lk.destination.page].obj, Name(lk.destination.mode), *lk.destination.args])
            elif lk.kind == "goto" and lk.destination is not None:
                na[Name("/A")] = Dictionary(
                    S=Name("/GoTo"),
                    D=Array([out_pdf.pages[lk.destination.page].obj, Name(lk.destination.mode), *lk.destination.args]),
                )
            elif lk.kind == "uri" and lk.uri:
                na[Name("/A")] = Dictionary(S=Name("/URI"), URI=pikepdf.String(lk.uri))
            kept_links += 1
            cleaned.append(out_pdf.make_indirect(na))
        if len(cleaned):
            dst_page[Name("/Annots")] = cleaned
        elif Name("/Annots") in dst_page:
            del dst_page[Name("/Annots")]
    return kept_links, omitted_links


def _pdfium_text(doc: pdfium.PdfDocument, index: int) -> str:
    page = doc[index]
    try:
        tp = page.get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()
    finally:
        page.close()


def _verify_part(
    source_bytes: bytes,
    src_doc: pdfium.PdfDocument,
    part_bytes: bytes,
    indices: list[int],
    signatures: list[Any],
    plan: NavigationPlan | None,
    has_binder_session: bool,
) -> None:
    with _open(part_bytes) as copy:
        if len(copy.pages) != len(indices):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part has the wrong page count.")
        if has_binder_session and _has_binder_session(copy):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "Embedded binder session was not stripped from a split part.")
        if [_signature(p) for p in copy.pages] != signatures:
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part's page geometry or content differs from source.")
        if plan is not None:
            if not navigation_matches(copy, plan):
                raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part's navigation does not match its plan.")
            audit_resources(copy)
            page_objects = {obj.objgen for obj in copy.objects if isinstance(obj, Dictionary) and obj.get("/Type") == Name.Page}
            if page_objects != {p.obj.objgen for p in copy.pages}:
                raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part retained references to omitted pages.")

    with pdfium.PdfDocument(part_bytes) as part_doc:
        for out_i, src_i in enumerate(indices):
            if _render_digest(src_doc, src_i) != _render_digest(part_doc, out_i):
                raise SplitRefusal("SPLIT_VERIFY_FAILED", f"Page {src_i + 1} renders differently in its split output.")
            if _pdfium_text(src_doc, src_i) != _pdfium_text(part_doc, out_i):
                raise SplitRefusal("SPLIT_VERIFY_FAILED", f"Page {src_i + 1} extracted text differs in its split output.")


def _canonical_token(digest: str, mode: str, pages_per_part: int | None, prefix: str, parts: list[dict[str, Any]]) -> str:
    payload = [
        "split-pdf-v1",
        digest,
        mode,
        pages_per_part,
        prefix,
        [(p["filename"], p["page_indices"]) for p in parts],
    ]
    return sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def _check_output_dir_targets(output_dir: str, filenames: list[str], source_path: str) -> Path:
    if not output_dir or not isinstance(output_dir, str):
        raise SplitRefusal("SPLIT_INVALID_OUTPUT", "Choose an output folder for the split PDFs.")
    out_dir = Path(output_dir)
    if not out_dir.exists() or not out_dir.is_dir():
        raise SplitRefusal("SPLIT_INVALID_OUTPUT", "The chosen output folder does not exist.")
    src_real = os.path.realpath(source_path)
    for name in filenames:
        if os.sep in name or (os.altsep and os.altsep in name) or name in ("", ".", ".."):
            raise SplitRefusal("SPLIT_INVALID_OUTPUT", f"Unsafe output filename: {name}")
        target = out_dir / name
        if os.path.lexists(target):
            raise SplitRefusal("SPLIT_OUTPUT_EXISTS", f"Refusing to overwrite existing file: {name}")
        if os.path.realpath(target) == src_real:
            raise SplitRefusal("SPLIT_OUTPUT_EXISTS", f"Output file cannot match the source PDF: {name}")
    return out_dir


def _publish_all_or_nothing(
    out_dir: Path,
    files: list[tuple[str, bytes]],
    before_commit: Callable[[], None],
    *,
    _fail_on_part: int | None = None,
) -> list[str]:
    """Stage every file in `out_dir`, verify source unchanged, and commit all or none."""
    staged: list[tuple[str, str]] = []
    published: list[str] = []
    try:
        for idx, (filename, data) in enumerate(files):
            target = out_dir / filename
            if os.path.lexists(target):
                raise SplitRefusal("SPLIT_OUTPUT_EXISTS", f"Refusing to overwrite existing file: {filename}")
            fd, tmp_path = tempfile.mkstemp(dir=out_dir, prefix=".split-part-", suffix=".tmp")
            try:
                os.chmod(tmp_path, 0o600)
                with os.fdopen(fd, "wb") as f:
                    fd = -1
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
            except Exception:
                if fd >= 0:
                    os.close(fd)
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            staged.append((tmp_path, str(target)))

        before_commit()

        for idx, (tmp_path, target_path) in enumerate(staged):
            if _fail_on_part is not None and idx == _fail_on_part:
                raise OSError("Simulated mid-write failure")
            if os.path.lexists(target_path):
                raise SplitRefusal("SPLIT_OUTPUT_EXISTS", f"Refusing to overwrite existing file: {Path(target_path).name}")
            if os.name != "nt":
                os.link(tmp_path, target_path)
                published.append(target_path)
                os.unlink(tmp_path)
            else:
                os.replace(tmp_path, target_path)
                published.append(target_path)
        return published
    except Exception:
        for p in published:
            try:
                os.unlink(p)
            except OSError:
                pass
        raise
    finally:
        for tmp_path, _ in staged:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass


def split_pdf_info(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _snapshot(str(command.get("path") or ""))
    with _open(data) as pdf:
        labels, has_session = _preflight(pdf)
        top_bms = _read_top_level_bookmarks(pdf)
    warnings: list[str] = []
    if has_session:
        warnings.append(
            "This file contains an editable LedgerPDF binder session. Splitting changes page count, so split files will keep visual marks but strip the editable binder session."
        )
    return {
        "source_sha256": digest,
        "page_count": len(labels),
        "labels": labels,
        "top_level_bookmarks": [
            {"title": b.title, "page": (b.page + 1) if b.page is not None else None, "reason": b.reason}
            for b in top_bms
        ],
        "has_binder_session": has_session,
        "warnings": warnings,
    }


def split_pdf(
    command: dict[str, Any],
    *,
    apply: bool,
    _fail_on_part: int | None = None,
) -> dict[str, Any]:
    src_path = str(command.get("path") or "")
    expected = command.get("source_sha256")
    if not isinstance(expected, str) or len(expected) != 64:
        raise SplitRefusal("SPLIT_SOURCE_CHANGED", "Inspect the source PDF before splitting.")
    mode = str(command.get("mode") or "")
    pages_per_part = command.get("pages_per_part")
    if pages_per_part is not None and type(pages_per_part) is not int:
        raise SplitRefusal("SPLIT_INVALID_OPTIONS", "pages_per_part must be a whole number.")
    prefix = str(command.get("prefix") or "")
    output_dir = str(command.get("output_dir") or "")

    source_bytes, digest = _snapshot(src_path, expected)
    with _open(source_bytes) as pdf:
        all_labels, has_session = _preflight(pdf)
        parts_plan, warnings, skipped_bookmarks = _plan_parts(pdf, mode, pages_per_part, prefix)
        token = _canonical_token(digest, mode, pages_per_part, prefix, parts_plan)
        if apply and token != command.get("preview_id"):
            raise SplitRefusal("SPLIT_SOURCE_CHANGED", "Preview this exact split configuration before saving.")
        if has_session:
            warnings.append(
                "Embedded LedgerPDF binder session will be stripped from every split file; baked visual marks stay visible."
            )
            if apply and command.get("confirm_strip_session") is not True:
                raise SplitRefusal(
                    "SPLIT_CONFIRMATION_REQUIRED",
                    "Confirm stripping the editable LedgerPDF binder session before splitting.",
                )

        # Ensure complete disjoint coverage of every source page (SP-2)
        flat_indices = [idx for p in parts_plan for idx in p["page_indices"]]
        if flat_indices != list(range(len(all_labels))):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "Split plan does not cover every source page exactly once.")

        out_dir: Path | None = None
        if output_dir:
            out_dir = _check_output_dir_targets(output_dir, [p["filename"] for p in parts_plan], src_path)

        built_files: list[tuple[str, bytes]] = []
        total_kept_links = 0
        total_omitted_links = 0
        total_kept_bms = 0
        total_omitted_bms = 0
        enriched_parts: list[dict[str, Any]] = []

        with pdfium.PdfDocument(source_bytes) as src_doc:
            for part in parts_plan:
                indices = part["page_indices"]
                part_labels = [all_labels[i] for i in indices]
                signatures = [_signature(pdf.pages[i]) for i in indices]
                part_bytes, nav_counts, nav_plan = _extract_part_bytes_and_nav(
                    pdf, indices, part_labels, has_binder_session=has_session
                )
                _verify_part(
                    source_bytes,
                    src_doc,
                    part_bytes,
                    indices,
                    signatures,
                    nav_plan,
                    has_session,
                )
                total_kept_links += nav_counts["kept_links"]
                total_omitted_links += nav_counts["omitted_links"]
                total_kept_bms += nav_counts["kept_bookmarks"]
                total_omitted_bms += nav_counts["omitted_bookmarks"]
                built_files.append((part["filename"], part_bytes))
                enriched_parts.append({
                    **part,
                    "labels": part_labels,
                    "page_count": len(indices),
                    "sha256": sha256(part_bytes).hexdigest(),
                    **nav_counts,
                })

    if total_omitted_links > 0:
        warnings.append(f"{total_omitted_links} cross-part link(s) point outside their part and will be removed.")
    if total_omitted_bms > 0:
        warnings.append(f"{total_omitted_bms} cross-part bookmark(s) point outside their part and will be removed.")

    result: dict[str, Any] = {
        "source_sha256": digest,
        "page_count": len(all_labels),
        "mode": mode,
        "pages_per_part": pages_per_part,
        "prefix": prefix,
        "preview_id": token,
        "parts": enriched_parts,
        "skipped_bookmarks": skipped_bookmarks,
        "warnings": warnings,
        "has_binder_session": has_session,
        "will_strip_binder_session": has_session,
        "kept_links": total_kept_links,
        "omitted_links": total_omitted_links,
        "kept_bookmarks": total_kept_bms,
        "omitted_bookmarks": total_omitted_bms,
    }

    if apply:
        if out_dir is None:
            raise SplitRefusal("SPLIT_INVALID_OUTPUT", "Choose an output folder for the split PDFs.")
        written_paths = _publish_all_or_nothing(
            out_dir,
            built_files,
            before_commit=lambda: _snapshot(src_path, digest),
            _fail_on_part=_fail_on_part,
        )
        result["output_dir"] = str(out_dir)
        result["outputs"] = [
            {"filename": name, "path": wp, "sha256": sha256(data).hexdigest()}
            for (name, data), wp in zip(built_files, written_paths)
        ]
    return result
