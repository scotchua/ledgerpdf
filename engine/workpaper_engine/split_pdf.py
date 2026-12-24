"""Split an ordinary PDF or LedgerPDF binder by top-level bookmarks or every N pages.

Reuses page-copying, navigation remapping, page-label, snapshot, exclusive publish,
signature-detection, and binder-session helpers from `extract_pages`,
`extract_navigation`, `extract_resources`, `page_labels`, `pdf_snapshot`,
`edit_copy_io`, `comment_status_copy`, and `session_store`.

Guarantees:
- SP-1: One operation supports `mode="bookmarks"` and `mode="every_n"`.
- SP-2: Every output is verified page-for-page against the source (total page count,
  zero lost/repeated pages, exact extracted text via PDFium, exact rendered digest via PDFium).
- SP-3: Pages before the first bookmark get their own file; multiple bookmarks on the same
  page are merged with a warning; bookmarks with no local page destination are skipped with
  a warning; out-of-order bookmarks are sorted in ascending physical order with a warning.
- SP-4: Windows/macOS safe unique filenames, never overwrite existing files or dangling
  symlinks, and atomic all-or-nothing publication using `_publish_exclusively` on all OSes.
- SP-5: Intra-part links and bookmarks (including named `/Names /Dests` and `/Dests` targets)
  are remapped and preserved; cross-part links and truly lost bookmarks are disclosed accurately.
- SP-6: Signed PDFs (including direct `/V` signatures via `has_signed_field`), encrypted PDFs,
  interactive fillable forms, and changed sources after preview are refused; LedgerPDF binder
  sessions are stripped with explicit preview warning and confirmation; tag/attachment loss is
  disclosed in preview warnings.
- Isolation (SPL-1): Every split output is built without following cross-page references and
  unconditionally verified for zero stray pages, forms, widgets, or foreign annotations.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Any, Callable
from urllib.parse import urlsplit

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium

from . import session_store
from .comment_status_copy import has_signed_field
from .edit_copy_io import _publish_exclusively
from .extract_navigation import (
    MAX_BOOKMARKS,
    MAX_DEPTH,
    MAX_TEXT,
    Destination,
    NavigationPlan,
    _DEST_ARGS,
    _number,
    navigation_matches,
    read_navigation,
    write_navigation,
)
from .extract_pages import (
    PAGE_CONTENT,
    _labels,
    _render_digest,
    _signature,
)
from .extract_resources import audit_resources, remove_private_resource_metadata
from .ocr_provenance import PAGE_MARKER, saved_ocr_backend
from .page_labels import write_page_labels
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

MAX_SPLIT_PAGES = 500
MAX_FILENAME_LEN = 100
MAX_NAMED_DESTS = 20_000
MAX_REF_DEPTH = 64
MAX_REF_NODES = 10_000

_WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')

_ANNOT_SUBTYPES = frozenset({
    Name("/Text"), Name("/Link"), Name("/FreeText"), Name("/Popup"),
    Name("/Stamp"), Name("/Highlight"), Name("/Underline"), Name("/StrikeOut"),
    Name("/Squiggly"), Name("/Ink"), Name("/Square"), Name("/Circle"),
    Name("/Line"), Name("/Polygon"), Name("/PolyLine"), Name("/Caret"),
    Name("/Redact"), Name("/FileAttachment"), Name("/Widget"),
    Name("/Sound"), Name("/Movie"), Name("/Screen"), Name("/PrinterMark"),
    Name("/TrapNet"), Name("/Watermark"), Name("/3D"), Name("/RichMedia"),
})
_UNSAFE_ANNOT_KEYS = frozenset({
    "/P", "/Parent", "/Kids", "/StructParent", "/StructParents",
    "/AA", "/A", "/Dest", "/IRT", "/Popup", "/FS", "/V", "/DV", "/FT",
})
_LINK_STYLE_KEYS = frozenset({
    "/Rect", "/Border", "/BS", "/C", "/H", "/F",
    "/QuadPoints", "/Contents", "/NM",
})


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


@dataclass(frozen=True)
class _OutlineNode:
    bm_id: int
    title: str
    source_page: int | None
    dest: Destination | None
    color: tuple[Decimal, Decimal, Decimal] | None
    flags: int
    closed: bool
    children: tuple["_OutlineNode", ...]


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
    if has_signed_field(pdf):
        return True
    if Name("/Perms") in pdf.Root and pdf.Root.get(Name("/Perms")) is not None:
        return True
    for obj in pdf.objects:
        if not isinstance(obj, (Dictionary, Stream)):
            continue
        if obj.get(Name("/Type")) == Name("/Sig") or Name("/ByteRange") in obj:
            return True
        if obj.get(Name("/Subtype")) == Name("/Widget") and obj.get(Name("/FT")) == Name("/Sig"):
            return True
    # Bounded scan of page /Annots (covers direct dicts and inherited /Parent /FT /Sig)
    for page in pdf.pages:
        annots = page.obj.get(Name("/Annots"))
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if not isinstance(annot, Dictionary):
                continue
            cur: Any = annot
            depth = 0
            seen: set[tuple[int, int] | int] = set()
            while isinstance(cur, Dictionary) and depth <= MAX_REF_DEPTH:
                key = cur.objgen if cur.is_indirect else id(cur)
                if key in seen:
                    break
                seen.add(key)
                if cur.get(Name("/Type")) == Name("/Sig") or Name("/ByteRange") in cur:
                    return True
                val = cur.get(Name("/V"))
                if isinstance(val, Dictionary) and (val.get(Name("/Type")) == Name("/Sig") or Name("/ByteRange") in val):
                    return True
                if cur.get(Name("/FT")) == Name("/Sig") and val is not None:
                    return True
                cur = cur.get(Name("/Parent"))
                depth += 1
    return False


def _has_fillable_forms(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get(Name("/AcroForm"))
    if isinstance(acro, Dictionary):
        fields = acro.get(Name("/Fields"))
        if isinstance(fields, Array) and len(fields) > 0:
            return True
    for page in pdf.pages:
        annots = page.obj.get(Name("/Annots"))
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if isinstance(annot, Dictionary) and annot.get(Name("/Subtype")) == Name("/Widget"):
                return True
    return False


def _has_structure_tags(pdf: pikepdf.Pdf) -> bool:
    if Name("/StructTreeRoot") in pdf.Root and pdf.Root.get(Name("/StructTreeRoot")) is not None:
        return True
    mark_info = pdf.Root.get(Name("/MarkInfo"))
    if isinstance(mark_info, Dictionary) and bool(mark_info.get(Name("/Marked"))):
        return True
    return False


def _has_attachments(pdf: pikepdf.Pdf) -> bool:
    names = pdf.Root.get(Name("/Names"))
    if isinstance(names, Dictionary):
        ef = names.get(Name("/EmbeddedFiles"))
        if isinstance(ef, Dictionary):
            if isinstance(ef.get(Name("/Names")), Array) and len(ef[Name("/Names")]) > 0:
                return True
            if isinstance(ef.get(Name("/Kids")), Array) and len(ef[Name("/Kids")]) > 0:
                return True
    af = pdf.Root.get(Name("/AF"))
    if isinstance(af, Array) and len(af) > 0:
        return True
    for page in pdf.pages:
        annots = page.obj.get(Name("/Annots"))
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if isinstance(annot, Dictionary) and annot.get(Name("/Subtype")) == Name("/FileAttachment"):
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


def _preflight(pdf: pikepdf.Pdf) -> tuple[list[str], bool, bool, bool]:
    if not 1 <= len(pdf.pages) <= MAX_SPLIT_PAGES:
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", f"Choose a PDF with 1 to {MAX_SPLIT_PAGES} pages.")
    if _has_signatures(pdf):
        raise SplitRefusal("SPLIT_SIGNED_PDF", "Signed PDFs cannot be split without invalidating digital signatures.")
    if _has_fillable_forms(pdf):
        raise SplitRefusal(
            "SPLIT_UNSUPPORTED_FORM",
            "This PDF contains interactive form fields. Splitting a fillable form is not supported because shared fields can carry data across pages; flatten a copy first.",
        )
    if len({page.obj.objgen for page in pdf.pages}) != len(pdf.pages):
        raise SplitRefusal("SPLIT_UNSUPPORTED_PDF", "This PDF reuses a page object and cannot be split reliably.")
    has_session = _has_binder_session(pdf)
    has_tags = _has_structure_tags(pdf)
    has_attachments = _has_attachments(pdf)
    try:
        labels = _labels(pdf)
    except Exception:
        labels = [str(i + 1) for i in range(len(pdf.pages))]
    return labels, has_session, has_tags, has_attachments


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


# ------------------------------------------------------ Named destinations (SPL-3)
def _load_named_destinations(pdf: pikepdf.Pdf) -> dict[str, Array]:
    """Load named destinations from both legacy `/Dests` dict and `/Names /Dests` tree."""
    dests: dict[str, Array] = {}

    def _record(key_raw: Any, val_raw: Any) -> None:
        if len(dests) >= MAX_NAMED_DESTS * 2:
            return
        arr: Array | None = None
        if isinstance(val_raw, Array):
            arr = val_raw
        elif isinstance(val_raw, Dictionary):
            inner = val_raw.get(Name("/D"))
            if isinstance(inner, Array):
                arr = inner
        if arr is None:
            return
        key_str = str(key_raw)
        dests[key_str] = arr
        stripped = key_str.lstrip("/")
        if stripped and stripped not in dests:
            dests[stripped] = arr

    legacy = pdf.Root.get(Name("/Dests"))
    if isinstance(legacy, Dictionary):
        for k, v in legacy.items():
            _record(k, v)

    names = pdf.Root.get(Name("/Names"))
    dests_tree = names.get(Name("/Dests")) if isinstance(names, Dictionary) else None
    if isinstance(dests_tree, Dictionary):
        stack: list[tuple[Dictionary, int]] = [(dests_tree, 0)]
        seen: set[tuple[int, int] | int] = set()
        while stack:
            node, depth = stack.pop()
            if depth > MAX_REF_DEPTH:
                break
            nk = node.objgen if node.is_indirect else id(node)
            if nk in seen:
                continue
            seen.add(nk)
            pairs = node.get(Name("/Names"))
            if isinstance(pairs, Array):
                for i in range(0, len(pairs) - 1, 2):
                    _record(pairs[i], pairs[i + 1])
            kids = node.get(Name("/Kids"))
            if isinstance(kids, Array):
                for kid in reversed(list(kids)):
                    if isinstance(kid, Dictionary):
                        stack.append((kid, depth + 1))
    return dests


def _resolve_dest_array(raw_dest: Any, named_dests: dict[str, Array]) -> Array | None:
    if isinstance(raw_dest, Array):
        return raw_dest
    if isinstance(raw_dest, (String, Name)):
        key = str(raw_dest)
        if key in named_dests:
            return named_dests[key]
        stripped = key.lstrip("/")
        if stripped in named_dests:
            return named_dests[stripped]
    return None


def _resolve_dest(
    raw_dest: Any,
    named_dests: dict[str, Array],
    source_pages: dict[tuple[int, int], int],
    selected_map: dict[int, int] | None = None,
) -> tuple[int | None, Destination | None]:
    """Return `(source_page_idx, Destination | None)` for a local destination."""
    arr = _resolve_dest_array(raw_dest, named_dests)
    if arr is None or len(arr) < 2:
        return None, None
    first = arr[0]
    if type(first) is int:
        src_idx = first
    else:
        src_idx = source_pages.get(getattr(first, "objgen", None))
    if src_idx is None or not 0 <= src_idx < len(source_pages):
        return None, None
    mode = arr[1]
    if not isinstance(mode, Name) or str(mode) not in _DEST_ARGS or len(arr) != _DEST_ARGS[str(mode)] + 2:
        return src_idx, Destination(selected_map[src_idx] if (selected_map and src_idx in selected_map) else src_idx, "/Fit", ())
    try:
        args = tuple(_number(item, nullable=str(mode) != "/FitR") for item in arr[2:])
        if str(mode) == "/FitR" and (args[0] >= args[2] or args[1] >= args[3]):
            return src_idx, None
    except ValueError:
        return src_idx, None
    if selected_map is not None:
        if src_idx not in selected_map:
            return src_idx, None
        return src_idx, Destination(selected_map[src_idx], str(mode), args)
    return src_idx, Destination(src_idx, str(mode), args)


def _resolve_node_dest(
    obj: Dictionary,
    named_dests: dict[str, Array],
    source_pages: dict[tuple[int, int], int],
    selected_map: dict[int, int] | None = None,
) -> tuple[str, int | None, Destination | None, str | None]:
    """Resolve `/Dest` or `/A` on a bookmark or link.

    Returns `(kind, source_page_idx, Destination | None, uri | None)`.
    `kind` is one of `"dest"`, `"goto"`, `"uri"`, `"external"`, `"none"`.
    """
    has_dest = Name("/Dest") in obj
    has_action = Name("/A") in obj
    if has_dest and not has_action:
        src_idx, dst = _resolve_dest(obj[Name("/Dest")], named_dests, source_pages, selected_map)
        return ("dest", src_idx, dst, None) if src_idx is not None else ("none", None, None, None)
    if has_action and not has_dest:
        action = obj.get(Name("/A"))
        if not isinstance(action, Dictionary):
            return ("none", None, None, None)
        s = action.get(Name("/S"))
        if s == Name("/GoTo"):
            src_idx, dst = _resolve_dest(action.get(Name("/D")), named_dests, source_pages, selected_map)
            return ("goto", src_idx, dst, None) if src_idx is not None else ("none", None, None, None)
        if s == Name("/URI"):
            if action.get(Name("/IsMap"), False) not in (False, 0):
                return ("external", None, None, None)
            uri = action.get(Name("/URI"))
            if not isinstance(uri, String) or len(str(uri)) > 2048 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in str(uri)):
                return ("external", None, None, None)
            parsed = urlsplit(str(uri))
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
                return ("external", None, None, None)
            return ("uri", None, None, str(uri))
        # /GoToR, /GoToE, /Launch, /JavaScript, etc. are never kept
        return ("external", None, None, None)
    return ("none", None, None, None)


# ------------------------------------------------------ Outline reading (SPL-3 & SPL-4)
def _read_top_level_bookmarks(
    pdf: pikepdf.Pdf,
    named_dests: dict[str, Array] | None = None,
) -> list[_TopBookmark]:
    """Read raw top-level outline entries, resolving named destinations."""
    root = pdf.Root.get(Name("/Outlines"))
    if root is None or not isinstance(root, Dictionary):
        return []
    first = root.get(Name("/First"))
    if first is None:
        return []
    if named_dests is None:
        named_dests = _load_named_destinations(pdf)
    source_pages = {page.obj.objgen: idx for idx, page in enumerate(pdf.pages)}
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
        kind, src_idx, dst, _ = _resolve_node_dest(node, named_dests, source_pages)
        if kind in ("dest", "goto") and src_idx is not None and dst is not None:
            items.append(_TopBookmark(title=title, page=src_idx, reason=None))
        else:
            items.append(_TopBookmark(title=title, page=None, reason="no local page destination"))
        nxt = node.get(Name("/Next"))
        if nxt is None or not isinstance(nxt, Dictionary):
            break
        node = nxt
    return items


def _read_full_outline(
    pdf: pikepdf.Pdf,
    named_dests: dict[str, Array],
    source_pages: dict[tuple[int, int], int],
) -> tuple[list[_OutlineNode], int]:
    """Walk the full source outline tree once, assigning unique IDs for SPL-4 accounting."""
    root = pdf.Root.get(Name("/Outlines"))
    if not isinstance(root, Dictionary) or Name("/First") not in root:
        return [], 0
    next_id = 0
    seen: set[tuple[int, int]] = set()

    def walk(first_node: Any, depth: int) -> tuple[_OutlineNode, ...]:
        nonlocal next_id
        if depth >= MAX_DEPTH:
            return ()
        out: list[_OutlineNode] = []
        node = first_node
        while isinstance(node, Dictionary):
            og = node.objgen
            if og != (0, 0):
                if og in seen or len(seen) >= MAX_BOOKMARKS:
                    break
                seen.add(og)
            bm_id = next_id
            next_id += 1
            raw_title = node.get(Name("/Title"))
            title = str(raw_title).strip() if raw_title is not None else f"Bookmark {bm_id + 1}"
            if len(title) > MAX_TEXT:
                title = title[:MAX_TEXT]
            kind, src_idx, dst, _ = _resolve_node_dest(node, named_dests, source_pages)
            valid_src = src_idx if (kind in ("dest", "goto") and dst is not None) else None
            color = None
            raw_c = node.get(Name("/C"))
            if isinstance(raw_c, Array) and len(raw_c) == 3:
                try:
                    c_vals = tuple(_number(v) for v in raw_c)
                    if all(v is not None and 0 <= v <= 1 for v in c_vals):
                        color = c_vals  # type: ignore[assignment]
                except ValueError:
                    color = None
            flags_raw = node.get(Name("/F"), 0)
            flags = flags_raw if type(flags_raw) is int and 0 <= flags_raw <= 3 else 0
            count_raw = node.get(Name("/Count"), 0)
            closed = isinstance(count_raw, int) and not isinstance(count_raw, bool) and count_raw < 0
            children = walk(node.get(Name("/First")), depth + 1)
            out.append(_OutlineNode(
                bm_id=bm_id,
                title=title,
                source_page=valid_src,
                dest=dst if valid_src is not None else None,
                color=color,
                flags=flags,
                closed=closed,
                children=children,
            ))
            nxt = node.get(Name("/Next"))
            node = nxt if isinstance(nxt, Dictionary) else None
        return tuple(out)

    tree = list(walk(root.get(Name("/First")), 0))
    return tree, next_id


def _write_part_outline(
    out_pdf: pikepdf.Pdf,
    source_tree: list[_OutlineNode],
    selected_map: dict[int, int],
    kept_bm_ids: set[int],
) -> int:
    """Build outline entries pointing inside this part; record kept IDs into `kept_bm_ids`."""
    kept_here = 0

    def build(nodes: tuple[_OutlineNode, ...] | list[_OutlineNode]) -> list[pikepdf.OutlineItem]:
        nonlocal kept_here
        result: list[pikepdf.OutlineItem] = []
        for n in nodes:
            kids = build(n.children)
            if n.source_page is not None and n.source_page in selected_map and n.dest is not None:
                kept_here += 1
                kept_bm_ids.add(n.bm_id)
                out_page = selected_map[n.source_page]
                oi = pikepdf.OutlineItem(
                    n.title,
                    Array([out_pdf.pages[out_page].obj, Name(n.dest.mode), *n.dest.args]),
                )
                oi.children.extend(kids)
                result.append(oi)
            else:
                result.extend(kids)
        return result

    built = build(source_tree)
    if built:
        with out_pdf.open_outline(max_depth=MAX_DEPTH + 1, strict=True) as dst_outline:
            dst_outline.root.clear()
            dst_outline.root.extend(built)
    return kept_here


# ------------------------------------------------------ Planning (SP-1 & SP-3)
def _plan_parts(
    pdf: pikepdf.Pdf,
    mode: str,
    pages_per_part: int | None,
    prefix: str,
    named_dests: dict[str, Array],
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
        top = _read_top_level_bookmarks(pdf, named_dests)
        if not top:
            raise SplitRefusal("SPLIT_NO_BOOKMARKS", "This PDF has no top-level bookmarks to split by.")
        valid: list[tuple[str, int]] = []
        for bm in top:
            if bm.page is None:
                skipped_bookmarks.append({"title": bm.title, "reason": bm.reason or "no local page destination"})
                warnings.append(f"Skipped bookmark '{bm.title}' ({bm.reason or 'no local page destination'}).")
            else:
                valid.append((bm.title, bm.page))
        if not valid:
            raise SplitRefusal("SPLIT_NO_BOOKMARKS", "None of the top-level bookmarks point to a page in this PDF.")

        max_seen = -1
        for title, p_idx in valid:
            if p_idx < max_seen:
                warnings.append(
                    f"Out-of-order bookmark '{title}' (page {p_idx + 1}); bookmarks were sorted in ascending physical page order so every page appears once."
                )
            else:
                max_seen = p_idx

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


# ------------------------------------------------------ Part-scoped annotation copy (SPL-1)
def _contains_forbidden_ref(val: Any, forbidden: set[tuple[int, int]]) -> bool:
    """Return True if `val` contains any indirect reference in `forbidden` or exceeds limits."""
    stack: list[tuple[Any, int]] = [(val, 0)]
    visited: set[tuple[int, int] | int] = set()
    seen_nodes = 0
    while stack:
        cur, depth = stack.pop()
        if depth > MAX_REF_DEPTH:
            return True
        if isinstance(cur, (Dictionary, Stream, Array)):
            og = cur.objgen if cur.is_indirect else (0, 0)
            if og != (0, 0):
                if og in forbidden:
                    return True
                if og in visited:
                    continue
                visited.add(og)
            else:
                oid = id(cur)
                if oid in visited:
                    continue
                visited.add(oid)
            seen_nodes += 1
            if seen_nodes > MAX_REF_NODES:
                return True
            if isinstance(cur, (Dictionary, Stream)):
                if cur.get(Name("/Type")) == Name("/Page") or cur.get(Name("/Subtype")) == Name("/Widget"):
                    return True
                for k, v in cur.items():
                    if str(k) in ("/Parent", "/Kids", "/P", "/IRT", "/Popup", "/AA", "/A", "/Dest", "/StructParent"):
                        if isinstance(v, (Dictionary, Stream, Array)) and v.is_indirect and v.objgen in forbidden:
                            return True
                    stack.append((v, depth + 1))
            elif isinstance(cur, Array):
                for item in cur:
                    stack.append((item, depth + 1))
    return False


def _copy_safe_value(out_pdf: pikepdf.Pdf, val: Any, _depth: int = 0) -> Any:
    if _depth > MAX_REF_DEPTH:
        return None
    if isinstance(val, Stream):
        return out_pdf.copy_foreign(val)
    if isinstance(val, Dictionary):
        if val.is_indirect:
            return out_pdf.copy_foreign(val)
        cloned = Dictionary()
        for k, v in val.items():
            cloned[Name(str(k))] = _copy_safe_value(out_pdf, v, _depth + 1)
        return cloned
    if isinstance(val, Array):
        if val.is_indirect:
            return out_pdf.copy_foreign(val)
        return Array([_copy_safe_value(out_pdf, item, _depth + 1) for item in val])
    return val


def _copy_part_annotations(
    src_pdf: pikepdf.Pdf,
    out_pdf: pikepdf.Pdf,
    indices: list[int],
    source_pages: dict[tuple[int, int], int],
    selected_map: dict[int, int],
    named_dests: dict[str, Array],
) -> tuple[int, int, int]:
    """Copy ONLY part-local annotations without following cross-page references.

    Returns `(kept_links, omitted_links, detached_replies)`.
    """
    selected_set = set(indices)
    forbidden: set[tuple[int, int]] = set()
    for p_idx, page in enumerate(src_pdf.pages):
        if page.obj.objgen != (0, 0):
            forbidden.add(page.obj.objgen)
        if p_idx not in selected_set:
            annots = page.obj.get(Name("/Annots"))
            if isinstance(annots, Array):
                for a in annots:
                    if isinstance(a, Dictionary) and a.is_indirect:
                        forbidden.add(a.objgen)
    if src_pdf.Root.is_indirect:
        forbidden.add(src_pdf.Root.objgen)
    pages_root = src_pdf.Root.get(Name("/Pages"))
    if isinstance(pages_root, Dictionary) and pages_root.is_indirect:
        forbidden.add(pages_root.objgen)

    # Pass 1: build fresh dicts for each allowed annotation on pages in `indices`
    annot_map: dict[tuple[int, int], pikepdf.Object] = {}
    deferred_links: list[tuple[int, pikepdf.Object, Dictionary]] = []
    page_annots: list[Array] = [Array() for _ in indices]
    kept_links = 0
    omitted_links = 0
    detached_replies = 0

    for out_i, src_i in enumerate(indices):
        src_annots = src_pdf.pages[src_i].obj.get(Name("/Annots"))
        if not isinstance(src_annots, Array):
            continue
        dst_page = out_pdf.pages[out_i].obj
        for annot in src_annots:
            if not isinstance(annot, Dictionary):
                continue
            subtype = annot.get(Name("/Subtype"))
            if subtype == Name("/Widget"):
                raise SplitRefusal(
                    "SPLIT_UNSUPPORTED_FORM",
                    "This PDF contains interactive form fields and cannot be split safely.",
                )
            if subtype == Name("/FileAttachment"):
                # Dropped cleanly and disclosed by has_attachments warning (SPL-5)
                continue
            if subtype == Name("/Link"):
                kind, src_target, dst, uri = _resolve_node_dest(annot, named_dests, source_pages, selected_map)
                if kind in ("dest", "goto") and dst is not None:
                    pass
                elif kind == "uri" and uri is not None:
                    pass
                else:
                    omitted_links += 1
                    continue
                na = Dictionary(Type=Name("/Annot"), Subtype=Name("/Link"), P=dst_page)
                for sk in _LINK_STYLE_KEYS:
                    if sk in annot and not _contains_forbidden_ref(annot[Name(sk)], forbidden):
                        na[Name(sk)] = _copy_safe_value(out_pdf, annot[Name(sk)])
                if kind == "dest" and dst is not None:
                    na[Name("/Dest")] = Array([out_pdf.pages[dst.page].obj, Name(dst.mode), *dst.args])
                elif kind == "goto" and dst is not None:
                    na[Name("/A")] = Dictionary(
                        S=Name("/GoTo"),
                        D=Array([out_pdf.pages[dst.page].obj, Name(dst.mode), *dst.args]),
                    )
                elif kind == "uri" and uri is not None:
                    na[Name("/A")] = Dictionary(S=Name("/URI"), URI=String(uri))
                indirect = out_pdf.make_indirect(na)
                kept_links += 1
                if annot.is_indirect:
                    annot_map[annot.objgen] = indirect
                page_annots[out_i].append(indirect)
                continue

            # Ordinary non-link annotation (tick, note, tape, stamp, popup, highlight, etc.)
            fresh = Dictionary(P=dst_page)
            for k, v in annot.items():
                ks = str(k)
                if ks in _UNSAFE_ANNOT_KEYS:
                    continue
                if _contains_forbidden_ref(v, forbidden):
                    # Drop only the unsafe sub-reference rather than leaking foreign data
                    continue
                fresh[Name(ks)] = _copy_safe_value(out_pdf, v)
            indirect = out_pdf.make_indirect(fresh)
            if annot.is_indirect:
                annot_map[annot.objgen] = indirect
            deferred_links.append((out_i, indirect, annot))
            page_annots[out_i].append(indirect)

    # Pass 2: remap intra-part /IRT, /Popup, and (/Popup)/Parent strictly within annot_map
    for _, dst_annot, src_annot in deferred_links:
        irt = src_annot.get(Name("/IRT"))
        if isinstance(irt, Dictionary) and irt.is_indirect:
            if irt.objgen in annot_map:
                dst_annot[Name("/IRT")] = annot_map[irt.objgen]
            else:
                detached_replies += 1
        elif irt is not None:
            detached_replies += 1

        popup = src_annot.get(Name("/Popup"))
        if isinstance(popup, Dictionary) and popup.is_indirect and popup.objgen in annot_map:
            dst_annot[Name("/Popup")] = annot_map[popup.objgen]

        if src_annot.get(Name("/Subtype")) == Name("/Popup"):
            parent = src_annot.get(Name("/Parent"))
            if isinstance(parent, Dictionary) and parent.is_indirect and parent.objgen in annot_map:
                dst_annot[Name("/Parent")] = annot_map[parent.objgen]

    for out_i, annots in enumerate(page_annots):
        dst_page = out_pdf.pages[out_i].obj
        if len(annots):
            dst_page[Name("/Annots")] = annots
        elif Name("/Annots") in dst_page:
            del dst_page[Name("/Annots")]

    return kept_links, omitted_links, detached_replies


# ------------------------------------------------------ Assembly & verification
def _extract_part_bytes_and_nav(
    pdf: pikepdf.Pdf,
    indices: list[int],
    labels: list[str],
    *,
    has_binder_session: bool,
    named_dests: dict[str, Array],
    source_outline: list[_OutlineNode],
    kept_bm_ids: set[int],
) -> tuple[bytes, dict[str, int], NavigationPlan | None]:
    """Assemble one split part with part-scoped annotations and accurate nav counts."""
    plan: NavigationPlan | None = None
    kept_links = 0
    omitted_links = 0
    kept_bookmarks = 0
    detached_replies = 0

    if not has_binder_session:
        try:
            plan = read_navigation(pdf, indices)
            kept_links = len(plan.links)
            omitted_links = plan.omitted_links
        except ValueError:
            plan = None

    with pikepdf.Pdf.new() as out:
        selected_map = {src_i: out_i for out_i, src_i in enumerate(indices)}
        source_pages = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
        for src_i in indices:
            original = pdf.pages[src_i].obj
            page = Dictionary(Type=Name.Page)
            for key in PAGE_CONTENT:
                if key in original:
                    page[key] = original[key]
            if PAGE_MARKER in original:
                estimate = Dictionary(Version=1)
                backend = saved_ocr_backend(original)
                if backend:
                    estimate.Backend = String(backend)
                page[PAGE_MARKER] = estimate
            out.pages.append(pikepdf.Page(pdf.make_indirect(page)))

        if pdf.Root.get("/WPT_Flattened") is True:
            out.Root["/WPT_Flattened"] = True
        if "/Lang" in pdf.Root:
            out.Root.Lang = String(str(pdf.Root.Lang))
        write_page_labels(out, labels)

        if plan is not None:
            write_navigation(out, plan)
            # Still record which outline nodes survived for accurate SPL-4 totals
            kept_bookmarks = _mark_kept_outline_ids(source_outline, selected_map, kept_bm_ids)
        else:
            kept_bookmarks = _write_part_outline(out, source_outline, selected_map, kept_bm_ids)
            kept_links, omitted_links, detached_replies = _copy_part_annotations(
                pdf, out, indices, source_pages, selected_map, named_dests
            )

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
        "omitted_bookmarks": 0,  # Per-part: bookmarks belonging to other parts are not lost (SPL-4)
        "detached_replies": detached_replies,
    }, plan


def _mark_kept_outline_ids(
    nodes: tuple[_OutlineNode, ...] | list[_OutlineNode],
    selected_map: dict[int, int],
    kept_bm_ids: set[int],
) -> int:
    count = 0
    for n in nodes:
        if n.source_page is not None and n.source_page in selected_map and n.dest is not None:
            kept_bm_ids.add(n.bm_id)
            count += 1
        count += _mark_kept_outline_ids(n.children, selected_map, kept_bm_ids)
    return count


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


def _attachment_icon_explains_difference(source_bytes: bytes, src_i: int, part_digest: Any) -> bool:
    """Whether the source page looks like its split page once its attached file icons are gone."""
    with _open(source_bytes) as source:
        page = source.pages[src_i].obj
        annots = page.get(Name("/Annots"))
        if not isinstance(annots, Array):
            return False
        kept = [a for a in annots
                if not (isinstance(a, Dictionary) and a.get(Name("/Subtype")) == Name("/FileAttachment"))]
        if len(kept) == len(annots):
            return False
        page[Name("/Annots")] = Array(kept)
        without_icons = BytesIO()
        source.save(without_icons)
    with pdfium.PdfDocument(without_icons.getvalue()) as doc:
        return _render_digest(doc, src_i) == part_digest


def _verify_part(
    source_bytes: bytes,
    src_doc: pdfium.PdfDocument,
    part_bytes: bytes,
    indices: list[int],
    signatures: list[Any],
    plan: NavigationPlan | None,
    has_binder_session: bool,
) -> None:
    """Unconditionally verify every split part for page, annotation, form, resource, and render integrity."""
    with _open(part_bytes) as copy:
        if len(copy.pages) != len(indices):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part has the wrong page count.")
        if has_binder_session and _has_binder_session(copy):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "Embedded binder session was not stripped from a split part.")
        if [_signature(p) for p in copy.pages] != signatures:
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part's page geometry or content differs from source.")

        # Unconditional isolation checks (SPL-1) — never skipped for fallback or binder paths!
        page_set = {p.obj.objgen for p in copy.pages}
        page_objects = {
            obj.objgen for obj in copy.objects
            if isinstance(obj, Dictionary) and obj.get(Name("/Type")) == Name.Page
        }
        if page_objects != page_set:
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part retained references to omitted pages.")
        if Name("/AcroForm") in copy.Root:
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part unexpectedly retained an interactive form dictionary.")

        allowed_annots: set[tuple[int, int]] = set()
        annot_owner_page: dict[tuple[int, int], tuple[int, int]] = {}
        for p in copy.pages:
            annots = p.obj.get(Name("/Annots"))
            if isinstance(annots, Array):
                for a in annots:
                    if isinstance(a, Dictionary) and a.is_indirect:
                        allowed_annots.add(a.objgen)
                        annot_owner_page[a.objgen] = p.obj.objgen

        for obj in copy.objects:
            if not isinstance(obj, Dictionary):
                continue
            subtype = obj.get(Name("/Subtype"))
            if subtype == Name("/Widget") or Name("/FT") in obj:
                raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part unexpectedly retained a form field object.")
            is_annot = obj.get(Name("/Type")) == Name("/Annot") or subtype in _ANNOT_SUBTYPES
            if is_annot:
                if obj.objgen not in allowed_annots:
                    raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part retained an annotation not belonging to its pages.")
                p_ref = obj.get(Name("/P"))
                if isinstance(p_ref, Dictionary) and p_ref.is_indirect:
                    if p_ref.objgen != annot_owner_page.get(obj.objgen):
                        raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part annotation references a foreign page.")
                for ref_key in (Name("/IRT"), Name("/Popup")):
                    ref_val = obj.get(ref_key)
                    if isinstance(ref_val, Dictionary) and ref_val.is_indirect and ref_val.objgen not in allowed_annots:
                        raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part annotation links to an omitted page's annotation.")
                if subtype == Name("/Popup"):
                    parent = obj.get(Name("/Parent"))
                    if isinstance(parent, Dictionary) and parent.is_indirect and parent.objgen not in allowed_annots:
                        raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part popup links to an omitted page's annotation.")

        if plan is not None and not navigation_matches(copy, plan):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "A split part's navigation does not match its plan.")
        try:
            audit_resources(copy)
        except ValueError as exc:
            raise SplitRefusal("SPLIT_VERIFY_FAILED", f"A split part failed resource isolation audit: {exc}") from None

    with pdfium.PdfDocument(part_bytes) as part_doc:
        for out_i, src_i in enumerate(indices):
            part_digest = _render_digest(part_doc, out_i)
            if _render_digest(src_doc, src_i) != part_digest:
                if _attachment_icon_explains_difference(source_bytes, src_i, part_digest):
                    raise SplitRefusal(
                        "SPLIT_ATTACHMENT_ICON",
                        f"Page {src_i + 1} shows an attached file icon. Splitting removes attached files, which would "
                        "change how the page looks. Remove the attachment from a copy, then split that copy.",
                    )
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
    """Stage every file in `out_dir`, verify source unchanged, and commit exclusively (all or none)."""
    staged: list[tuple[str, str]] = []
    published: list[str] = []
    try:
        for filename, data in files:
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
            try:
                _publish_exclusively(tmp_path, Path(target_path))
            except FileExistsError:
                raise SplitRefusal(
                    "SPLIT_OUTPUT_EXISTS",
                    f"Refusing to overwrite existing file: {Path(target_path).name}",
                ) from None
            published.append(target_path)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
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


def _loss_warnings(has_session: bool, has_tags: bool, has_attachments: bool) -> list[str]:
    warnings: list[str] = []
    if has_session:
        warnings.append(
            "This file contains an editable LedgerPDF binder session. Splitting changes page count, so split files will keep visual marks but strip the editable binder session."
        )
    if has_tags:
        warnings.append("Accessibility structure tags (for screen readers) will not be preserved in split files.")
    if has_attachments:
        warnings.append("Embedded file attachments will not be copied into split files.")
    return warnings


def split_pdf_info(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _snapshot(str(command.get("path") or ""))
    with _open(data) as pdf:
        labels, has_session, has_tags, has_attachments = _preflight(pdf)
        named_dests = _load_named_destinations(pdf)
        top_bms = _read_top_level_bookmarks(pdf, named_dests)
    warnings = _loss_warnings(has_session, has_tags, has_attachments)
    return {
        "source_sha256": digest,
        "page_count": len(labels),
        "labels": labels,
        "top_level_bookmarks": [
            {"title": b.title, "page": (b.page + 1) if b.page is not None else None, "reason": b.reason}
            for b in top_bms
        ],
        "has_binder_session": has_session,
        "has_structure_tags": has_tags,
        "has_attachments": has_attachments,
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
        all_labels, has_session, has_tags, has_attachments = _preflight(pdf)
        named_dests = _load_named_destinations(pdf)
        source_pages = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
        source_outline, total_source_bms = _read_full_outline(pdf, named_dests, source_pages)
        parts_plan, warnings, skipped_bookmarks = _plan_parts(pdf, mode, pages_per_part, prefix, named_dests)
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
        if has_tags:
            warnings.append("Accessibility structure tags (for screen readers) will not be preserved in split files.")
        if has_attachments:
            warnings.append("Embedded file attachments will not be copied into split files.")

        flat_indices = [idx for p in parts_plan for idx in p["page_indices"]]
        if flat_indices != list(range(len(all_labels))):
            raise SplitRefusal("SPLIT_VERIFY_FAILED", "Split plan does not cover every source page exactly once.")

        out_dir: Path | None = None
        if output_dir:
            out_dir = _check_output_dir_targets(output_dir, [p["filename"] for p in parts_plan], src_path)

        built_files: list[tuple[str, bytes]] = []
        total_kept_links = 0
        total_omitted_links = 0
        total_detached_replies = 0
        kept_bm_ids: set[int] = set()
        enriched_parts: list[dict[str, Any]] = []

        with pdfium.PdfDocument(source_bytes) as src_doc:
            for part in parts_plan:
                indices = part["page_indices"]
                part_labels = [all_labels[i] for i in indices]
                signatures = [_signature(pdf.pages[i]) for i in indices]
                part_bytes, nav_counts, nav_plan = _extract_part_bytes_and_nav(
                    pdf,
                    indices,
                    part_labels,
                    has_binder_session=has_session,
                    named_dests=named_dests,
                    source_outline=source_outline,
                    kept_bm_ids=kept_bm_ids,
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
                total_detached_replies += nav_counts.get("detached_replies", 0)
                built_files.append((part["filename"], part_bytes))
                enriched_parts.append({
                    **part,
                    "labels": part_labels,
                    "page_count": len(indices),
                    "sha256": sha256(part_bytes).hexdigest(),
                    "kept_links": nav_counts["kept_links"],
                    "omitted_links": nav_counts["omitted_links"],
                    "kept_bookmarks": nav_counts["kept_bookmarks"],
                    "omitted_bookmarks": 0,
                })

    total_kept_bms = len(kept_bm_ids)
    total_omitted_bms = max(0, total_source_bms - total_kept_bms)

    if total_omitted_links > 0:
        warnings.append(f"{total_omitted_links} link(s) will be removed because they open another part, another file, or a link type that splitting does not keep, such as an email address.")
    if total_omitted_bms > 0:
        warnings.append(f"{total_omitted_bms} bookmark(s) have no page destination in any output file and will be removed.")
    if total_detached_replies > 0:
        warnings.append(f"{total_detached_replies} comment reply link(s) pointed to another part and will be detached.")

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
        "has_structure_tags": has_tags,
        "has_attachments": has_attachments,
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
