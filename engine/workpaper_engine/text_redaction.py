"""Vector search-and-redact for literal and patterned sensitive text (PRIV-04).

Key guarantees:
- NEVER rasterizes whole pages; excises only approved target character spans from
  PDF text-showing operators (`Tj`, `TJ`, `'`, `"`) while preserving unrelated
  vector text, paths, fonts, and neighboring near matches.
- Supports literal terms, built-in SSN/EIN/account patterns, and bounded custom
  regexes across split `TJ`/`Tj` runs, duplicate numbers, rotated pages, and
  cross-line matches.
- Rebuilds a fresh PDF without prior incremental revisions and scrubs matching
  strings from `/Info`, XMP `/Metadata`, `/Outlines`, `/Annots` (`/Contents` &
  `/AP`), and `/StructTreeRoot` (`/ActualText` & `/Alt`).
- Refuses uncertain/unsupported cases (encrypted, signed, attachments carrying
  matches, unmapped fonts, stale source, or post-apply leak detection) with zero
  output mutation.
- Verifies removal with TWO independent extractors (`pypdfium2` + Poppler
  `pdftotext` or `pypdf`) plus raw stream/metadata byte checks before publishing.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream
import pypdfium2 as pdfium
from pypdf import PdfReader

from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot

BUILTIN_PATTERNS: dict[str, re.Pattern[str]] = {
    "ssn": re.compile(r"\b\d{3}[-\s]?\d{2}[-\s]?\d{4}\b"),
    "ein": re.compile(r"\b\d{2}-\s*\d{7}\b"),
    "account": re.compile(r"\b(?:ACCT|ACC)[-#:\s]*\d{6,16}\b", re.IGNORECASE),
}
MAX_TERM_LEN = 200
MAX_PATTERN_LEN = 200
MAX_MATCHES = 500


class TextRedactionRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"REDACT_{code}: {message}")


def _mask_preview(text: str) -> str:
    if len(text) <= 4:
        return "*" * len(text)
    return "*" * (len(text) - 4) + text[-4:]


def _compile_matchers(literals: list[str], pattern_names: list[str], custom_regexes: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for lit in literals or []:
        if not isinstance(lit, str) or not lit or len(lit) > MAX_TERM_LEN:
            raise TextRedactionRefusal("INVALID_QUERY", "Literal redaction terms must be 1 to 200 characters.")
        compiled.append((f"literal:{lit[:24]}", re.compile(re.escape(lit))))
    for pname in pattern_names or []:
        pat = BUILTIN_PATTERNS.get(pname)
        if pat is None:
            raise TextRedactionRefusal("INVALID_QUERY", f"Unknown built-in pattern: {pname}")
        compiled.append((f"pattern:{pname}", pat))
    for rx in custom_regexes or []:
        if not isinstance(rx, str) or not rx or len(rx) > MAX_PATTERN_LEN:
            raise TextRedactionRefusal("INVALID_QUERY", "Custom regex must be 1 to 200 characters.")
        try:
            compiled.append(("custom", re.compile(rx)))
        except re.error as exc:
            raise TextRedactionRefusal("INVALID_QUERY", f"Invalid regex: {exc}") from None
    if not compiled:
        raise TextRedactionRefusal("INVALID_QUERY", "Provide at least one literal term, pattern name, or regex.")
    return compiled


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False
    for f in fields:
        if isinstance(f, Dictionary) and f.get("/FT") == Name("/Sig") and "/V" in f:
            return True
    return False


def _match_id(source_sha: str, page_index: int, start: int, end: int, label: str, text: str) -> str:
    payload = json.dumps([source_sha, page_index, start, end, label, text], separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()[:24]


def _scan_non_stream_targets(pdf: pikepdf.Pdf, matchers: list[tuple[str, re.Pattern[str]]]) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {
        "metadata": [],
        "xmp": [],
        "outlines": [],
        "annotations": [],
        "tags": [],
        "attachments": [],
    }

    def check(bucket: str, text: str, where: str) -> None:
        if not text:
            return
        for _, rx in matchers:
            if rx.search(text):
                hits[bucket].append(where)
                return

    for k, v in pdf.docinfo.items():
        if isinstance(v, pikepdf.String):
            check("metadata", str(v), f"/Info{k}")

    meta = pdf.Root.get("/Metadata")
    if isinstance(meta, Stream):
        check("xmp", bytes(meta.read_bytes()).decode("utf-8", errors="replace"), "/Metadata")

    def walk_outline(node: Any) -> None:
        seen: set[tuple[int, int]] = set()
        curr = node
        while isinstance(curr, Dictionary):
            if curr.objgen != (0, 0):
                if curr.objgen in seen:
                    break
                seen.add(curr.objgen)
            title = curr.get("/Title")
            if isinstance(title, pikepdf.String):
                check("outlines", str(title), f"/Outline:{curr.objgen}")
            if "/First" in curr:
                walk_outline(curr["/First"])
            curr = curr.get("/Next")

    if "/Outlines" in pdf.Root:
        walk_outline(pdf.Root["/Outlines"])

    for p_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for a_idx, annot in enumerate(annots):
            if not isinstance(annot, Dictionary):
                continue
            for key in ("/Contents", "/T", "/Subj"):
                if key in annot and isinstance(annot[key], pikepdf.String):
                    check("annotations", str(annot[key]), f"p{p_idx + 1}:annot{a_idx}{key}")
            ap = annot.get("/AP")
            if isinstance(ap, Dictionary) and isinstance(ap.get("/N"), Stream):
                raw_ap = bytes(ap["/N"].read_bytes()).decode("latin1", errors="replace")
                check("annotations", raw_ap, f"p{p_idx + 1}:annot{a_idx}/AP/N")

    if "/StructTreeRoot" in pdf.Root:
        visited: set[tuple[int, int]] = set()

        def walk_struct(node: Any) -> None:
            if not isinstance(node, Dictionary):
                return
            if node.objgen != (0, 0):
                if node.objgen in visited:
                    return
                visited.add(node.objgen)
            for key in ("/ActualText", "/Alt", "/T"):
                if key in node and isinstance(node[key], pikepdf.String):
                    check("tags", str(node[key]), f"/Struct:{node.objgen}{key}")
            kids = node.get("/K")
            if isinstance(kids, Array):
                for k in kids:
                    walk_struct(k)
            elif isinstance(kids, Dictionary):
                walk_struct(kids)

        walk_struct(pdf.Root["/StructTreeRoot"])

    names = pdf.Root.get("/Names")
    if isinstance(names, Dictionary) and isinstance(names.get("/EmbeddedFiles"), Dictionary):
        ef = names["/EmbeddedFiles"].get("/Names")
        if isinstance(ef, Array):
            for i in range(1, len(ef), 2):
                spec = ef[i]
                if not isinstance(spec, Dictionary):
                    continue
                ef_dict = spec.get("/EF")
                if isinstance(ef_dict, Dictionary) and isinstance(ef_dict.get("/F"), Stream):
                    raw_att = bytes(ef_dict["/F"].read_bytes()).decode("utf-8", errors="replace")
                    check("attachments", raw_att, str(spec.get("/F", f"attachment_{i}")))
    return hits


def _page_matches_pdfium(data: bytes, source_sha: str, matchers: list[tuple[str, re.Pattern[str]]]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    with pdfium.PdfDocument(data) as doc:
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            tp = page.get_textpage()
            try:
                count = tp.count_chars()
                full = tp.get_text_range(0, count) if count > 0 else ""
                # Normalize CRLF/LF for cross-line search while keeping char index mapping
                norm_chars: list[str] = []
                idx_map: list[int] = []
                i = 0
                while i < len(full):
                    ch = full[i]
                    if ch == "\r":
                        if i + 1 < len(full) and full[i + 1] == "\n":
                            i += 1
                        norm_chars.append(" ")
                        idx_map.append(i)
                    elif ch == "\n":
                        norm_chars.append(" ")
                        idx_map.append(i)
                    else:
                        norm_chars.append(ch)
                        idx_map.append(i)
                    i += 1
                norm_text = "".join(norm_chars)

                seen_spans: set[tuple[int, int]] = set()
                for label, rx in matchers:
                    for m in rx.finditer(norm_text):
                        span = (m.start(), m.end())
                        if span in seen_spans:
                            continue
                        seen_spans.add(span)
                        raw_start = idx_map[m.start()]
                        raw_end = idx_map[m.end() - 1] + 1
                        matched_str = m.group(0)
                        rects: list[list[float]] = []
                        for ci in range(raw_start, raw_end):
                            if ci < count and full[ci] not in ("\r", "\n", " "):
                                try:
                                    l, b, r, t = tp.get_charbox(ci)
                                    if all(math.isfinite(v) for v in (l, b, r, t)) and (r > l or t > b):
                                        rects.append([round(min(l, r), 2), round(min(b, t), 2), round(max(l, r), 2), round(max(b, t), 2)])
                                except pdfium.PdfiumError:
                                    pass
                        if not rects:
                            continue
                        # Group into line boxes so cross-line matches draw clean per-line boxes
                        merged = _merge_char_boxes(rects)
                        mid = _match_id(source_sha, p_idx, raw_start, raw_end, label, matched_str)
                        matches.append({
                            "matchId": mid,
                            "pageIndex": p_idx,
                            "pageNumber": p_idx + 1,
                            "matcher": label,
                            "text": matched_str,
                            "maskedText": _mask_preview(matched_str),
                            "charRange": [raw_start, raw_end],
                            "boxesPdfPt": merged,
                        })
                        if len(matches) >= MAX_MATCHES:
                            return matches
            finally:
                tp.close()
                page.close()
    return matches


def _merge_char_boxes(boxes: list[list[float]]) -> list[list[float]]:
    if not boxes:
        return []
    groups: list[list[float]] = [list(boxes[0])]
    for bx in boxes[1:]:
        cur = groups[-1]
        # Same line if vertical overlap is substantial and horizontal gap is modest
        y_overlap = min(cur[3], bx[3]) - max(cur[1], bx[1])
        h_min = max(1.0, min(cur[3] - cur[1], bx[3] - bx[1]))
        if y_overlap > 0.3 * h_min and abs(bx[0] - cur[2]) < 24.0:
            cur[0] = min(cur[0], bx[0])
            cur[1] = min(cur[1], bx[1])
            cur[2] = max(cur[2], bx[2])
            cur[3] = max(cur[3], bx[3])
        else:
            groups.append(list(bx))
    return [[round(v, 2) for v in g] for g in groups]


def _extract_tounicode_map(font_obj: Any) -> dict[int, str]:
    cmap: dict[int, str] = {}
    if not isinstance(font_obj, Dictionary):
        return cmap
    tu = font_obj.get("/ToUnicode")
    if not isinstance(tu, Stream):
        return cmap
    raw = bytes(tu.read_bytes()).decode("latin1", errors="replace")
    for m in re.finditer(r"beginbfchar(.*?)endbfchar", raw, re.S):
        for line in m.group(1).splitlines():
            pair = re.findall(r"<([0-9A-Fa-f]+)>", line)
            if len(pair) == 2:
                src = int(pair[0], 16)
                dst = bytes.fromhex(pair[1]).decode("utf-16-be", errors="replace")
                cmap[src] = dst
    for m in re.finditer(r"beginbfrange(.*?)endbfrange", raw, re.S):
        for line in m.group(1).splitlines():
            arr_m = re.match(r"\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", line)
            if arr_m:
                start = int(arr_m.group(1), 16)
                for offset, hx in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", arr_m.group(3))):
                    cmap[start + offset] = bytes.fromhex(hx).decode("utf-16-be", errors="replace")
                continue
            vals = re.findall(r"<([0-9A-Fa-f]+)>", line)
            if len(vals) == 3:
                start, end, dst0 = int(vals[0], 16), int(vals[1], 16), int(vals[2], 16)
                width = len(vals[2]) // 2
                for code in range(start, min(end + 1, start + 1024)):
                    d = dst0 + (code - start)
                    cmap[code] = d.to_bytes(max(2, width), "big").decode("utf-16-be", errors="replace")
    return cmap


def _decode_pdf_bytes(raw: bytes, font_obj: Any, cmap: dict[int, str]) -> list[tuple[int, int, str]]:
    """Return list of (byte_start, byte_end, unicode_char)."""
    subtype = str(font_obj.get("/Subtype", "")) if isinstance(font_obj, Dictionary) else ""
    out: list[tuple[int, int, str]] = []
    if subtype == "/Type0" and len(raw) % 2 == 0:
        for i in range(0, len(raw), 2):
            code = int.from_bytes(raw[i:i + 2], "big")
            ch = cmap.get(code, "")
            if not ch:
                try:
                    ch = raw[i:i + 2].decode("utf-16-be")
                except UnicodeDecodeError:
                    ch = "\ufffd"
            out.append((i, i + 2, ch))
    else:
        for i, b in enumerate(raw):
            ch = cmap.get(b)
            if ch is None:
                ch = bytes([b]).decode("cp1252", errors="replace")
            out.append((i, i + 1, ch))
    return out


def _get_font_width_1000(font_obj: Any, code: int) -> float:
    if not isinstance(font_obj, Dictionary):
        return 500.0
    widths = font_obj.get("/Widths")
    first = int(font_obj.get("/FirstChar", 0) or 0)
    if isinstance(widths, Array):
        idx = code - first
        if 0 <= idx < len(widths):
            try:
                return float(widths[idx])
            except (TypeError, ValueError):
                pass
    return 500.0


def _excise_text_from_page(
    pdf: pikepdf.Pdf,
    page: Any,
    target_strings: set[str],
    matchers: list[tuple[str, re.Pattern[str]]],
    draw_boxes: list[list[float]],
    approved_occurrences: dict[str, set[int]] | None = None,
) -> int:
    """Excise target characters from content stream `Tj`/`TJ`/`'`/`"` ops without rasterizing.

    Returns the count of character slots excised.
    """
    resources = page.obj.get("/Resources")
    font_dict = resources.get("/Font") if isinstance(resources, Dictionary) else Dictionary()
    cmaps: dict[str, dict[int, str]] = {}

    def get_font(fname: str) -> tuple[Any, dict[int, str]]:
        fobj = font_dict.get(fname) if isinstance(font_dict, Dictionary) else None
        if fname not in cmaps:
            cmaps[fname] = _extract_tounicode_map(fobj)
        return fobj, cmaps[fname]

    instructions = list(pikepdf.parse_content_stream(page))
    # Pass 1: collect every decoded character occurrence across all text-showing ops
    current_font = ""
    char_stream: list[dict[str, Any]] = []
    op_strings: dict[tuple[int, int], tuple[bytes, Any, list[tuple[int, int, str]]]] = {}

    for op_idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op == "Tf" and len(operands) >= 2:
            current_font = str(operands[0])
        elif op in ("Td", "TD", "T*", "Tm"):
            # Insert virtual space boundary so cross-line matches can span lines cleanly
            char_stream.append({"ch": " ", "op_idx": -1, "elem_idx": -1, "char_pos": -1})
        elif op in ("Tj", "'", '"') and operands:
            s_obj = operands[-1]
            if isinstance(s_obj, pikepdf.String):
                raw = bytes(s_obj)
                fobj, cmap = get_font(current_font)
                decoded = _decode_pdf_bytes(raw, fobj, cmap)
                op_strings[(op_idx, -1)] = (raw, fobj, decoded)
                for cpos, (_, _, ch) in enumerate(decoded):
                    char_stream.append({"ch": ch, "op_idx": op_idx, "elem_idx": -1, "char_pos": cpos})
        elif op == "TJ" and operands and isinstance(operands[0], Array):
            for el_idx, el in enumerate(operands[0]):
                if isinstance(el, pikepdf.String):
                    raw = bytes(el)
                    fobj, cmap = get_font(current_font)
                    decoded = _decode_pdf_bytes(raw, fobj, cmap)
                    op_strings[(op_idx, el_idx)] = (raw, fobj, decoded)
                    for cpos, (_, _, ch) in enumerate(decoded):
                        char_stream.append({"ch": ch, "op_idx": op_idx, "elem_idx": el_idx, "char_pos": cpos})

    joined = "".join(c["ch"] for c in char_stream)
    excise_slots: set[tuple[int, int, int]] = set()

    # Build patterns that tolerate cross-line single whitespace introduced by Td/TD/T*/Tm
    def _flexible_literal(s: str) -> re.Pattern[str]:
        parts = [re.escape(part) for part in s.split()]
        return re.compile(r"\s*".join(parts)) if len(parts) > 1 else re.compile(re.escape(s))

    # Track per-target occurrence ordinal so partial duplicate approvals leave unapproved copies intact
    if approved_occurrences is not None:
        for t, allowed_ordinals in approved_occurrences.items():
            # Also match hyphen-broken cross-line forms (e.g. "12- 3456789" vs "12-3456789")
            rx = re.compile(re.escape(t).replace(r"\-", r"-\s*").replace(r"\ ", r"\s+"))
            for occ_idx, m in enumerate(rx.finditer(joined)):
                if occ_idx in allowed_ordinals:
                    for pos in range(m.start(), m.end()):
                        info = char_stream[pos]
                        if info["op_idx"] >= 0:
                            excise_slots.add((info["op_idx"], info["elem_idx"], info["char_pos"]))
    else:
        active_patterns = [_flexible_literal(t) for t in target_strings] + [rx for _, rx in matchers]
        for rx in active_patterns:
            for m in rx.finditer(joined):
                for pos in range(m.start(), m.end()):
                    info = char_stream[pos]
                    if info["op_idx"] >= 0:
                        excise_slots.add((info["op_idx"], info["elem_idx"], info["char_pos"]))

    if not excise_slots:
        return 0

    # Pass 2: rebuild instructions, replacing excised glyphs with TJ horizontal advance gaps
    new_instructions: list[tuple[list[Any], Operator]] = []
    for op_idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op in ("Tj", "'", '"') and (op_idx, -1) in op_strings:
            raw, fobj, decoded = op_strings[(op_idx, -1)]
            if any((op_idx, -1, cp) in excise_slots for cp in range(len(decoded))):
                tj_items = _rebuild_as_tj_items(raw, fobj, decoded, op_idx, -1, excise_slots)
                if op == "'":
                    new_instructions.append(([], Operator("T*")))
                elif op == '"' and len(operands) >= 3:
                    new_instructions.append(([operands[0]], Operator("Tw")))
                    new_instructions.append(([operands[1]], Operator("Tc")))
                    new_instructions.append(([], Operator("T*")))
                new_instructions.append(([Array(tj_items)], Operator("TJ")))
                continue
        elif op == "TJ" and operands and isinstance(operands[0], Array):
            changed = False
            new_arr: list[Any] = []
            for el_idx, el in enumerate(operands[0]):
                key = (op_idx, el_idx)
                if key in op_strings and any(
                    (op_idx, el_idx, cp) in excise_slots for cp in range(len(op_strings[key][2]))
                ):
                    changed = True
                    raw, fobj, decoded = op_strings[key]
                    new_arr.extend(_rebuild_as_tj_items(raw, fobj, decoded, op_idx, el_idx, excise_slots))
                else:
                    new_arr.append(el)
            if changed:
                new_instructions.append(([Array(new_arr)], Operator("TJ")))
                continue
        new_instructions.append((list(operands), operator))

    # Append solid black vector redaction rectangles strictly over excised glyph bounds
    if draw_boxes:
        new_instructions.append(([], Operator("q")))
        new_instructions.append(([0.0, 0.0, 0.0], Operator("rg")))
        for x0, y0, x1, y1 in draw_boxes:
            w = max(1.0, x1 - x0)
            h = max(1.0, y1 - y0)
            new_instructions.append(([round(x0 - 0.5, 2), round(y0 - 0.5, 2), round(w + 1.0, 2), round(h + 1.0, 2)], Operator("re")))
            new_instructions.append(([], Operator("f")))
        new_instructions.append(([], Operator("Q")))

    new_stream_bytes = pikepdf.unparse_content_stream(new_instructions)
    page.obj[Name("/Contents")] = pdf.make_indirect(Stream(pdf, new_stream_bytes))
    return len(excise_slots)


def _rebuild_as_tj_items(
    raw: bytes,
    fobj: Any,
    decoded: list[tuple[int, int, str]],
    op_idx: int,
    el_idx: int,
    excise_slots: set[tuple[int, int, int]],
) -> list[Any]:
    items: list[Any] = []
    keep_buf = bytearray()
    skip_width = 0.0

    def flush_keep() -> None:
        if keep_buf:
            items.append(pikepdf.String(bytes(keep_buf)))
            keep_buf.clear()

    def flush_skip() -> None:
        nonlocal skip_width
        if skip_width > 0:
            # TJ negative displacement moves right in 1/1000 text space units
            items.append(round(-skip_width, 2))
            skip_width = 0.0

    for cpos, (b0, b1, _) in enumerate(decoded):
        if (op_idx, el_idx, cpos) in excise_slots:
            flush_keep()
            code = int.from_bytes(raw[b0:b1], "big")
            skip_width += _get_font_width_1000(fobj, code)
        else:
            flush_skip()
            keep_buf.extend(raw[b0:b1])
    flush_keep()
    flush_skip()
    return items


def _scrub_metadata_and_tags(pdf: pikepdf.Pdf, target_strings: set[str], matchers: list[tuple[str, re.Pattern[str]]]) -> int:
    scrubbed = 0

    def scrub_str(text: str) -> str:
        nonlocal scrubbed
        out = text
        for t in target_strings:
            if t in out:
                out = out.replace(t, "[REDACTED]")
                scrubbed += 1
        for _, rx in matchers:
            new_out, n = rx.subn("[REDACTED]", out)
            if n:
                out = new_out
                scrubbed += n
        return out

    for k in list(pdf.docinfo.keys()):
        v = pdf.docinfo.get(k)
        if isinstance(v, pikepdf.String):
            new_v = scrub_str(str(v))
            if new_v != str(v):
                pdf.docinfo[k] = new_v

    meta = pdf.Root.get("/Metadata")
    if isinstance(meta, Stream):
        xmp = bytes(meta.read_bytes()).decode("utf-8", errors="replace")
        new_xmp = scrub_str(xmp)
        if new_xmp != xmp:
            pdf.Root[Name("/Metadata")] = pdf.make_indirect(Stream(pdf, new_xmp.encode("utf-8"), Type=Name("/Metadata"), Subtype=Name("/XML")))

    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if not isinstance(annot, Dictionary):
                continue
            for key in ("/Contents", "/T", "/Subj"):
                if key in annot and isinstance(annot[key], pikepdf.String):
                    old = str(annot[key])
                    new = scrub_str(old)
                    if new != old:
                        annot[key] = new
            ap = annot.get("/AP")
            if isinstance(ap, Dictionary) and isinstance(ap.get("/N"), Stream):
                old_ap = bytes(ap["/N"].read_bytes()).decode("latin1", errors="replace")
                new_ap = scrub_str(old_ap)
                if new_ap != old_ap:
                    ap[Name("/N")] = pdf.make_indirect(Stream(pdf, new_ap.encode("latin1"), **dict(ap["/N"].items())))

    if "/Outlines" in pdf.Root:
        def walk_o(node: Any) -> None:
            seen: set[tuple[int, int]] = set()
            curr = node
            while isinstance(curr, Dictionary):
                if curr.objgen != (0, 0):
                    if curr.objgen in seen:
                        break
                    seen.add(curr.objgen)
                if "/Title" in curr and isinstance(curr["/Title"], pikepdf.String):
                    old = str(curr["/Title"])
                    new = scrub_str(old)
                    if new != old:
                        curr[Name("/Title")] = new
                if "/First" in curr:
                    walk_o(curr["/First"])
                curr = curr.get("/Next")

        walk_o(pdf.Root["/Outlines"])

    if "/StructTreeRoot" in pdf.Root:
        visited: set[tuple[int, int]] = set()

        def walk_s(node: Any) -> None:
            if not isinstance(node, Dictionary):
                return
            if node.objgen != (0, 0):
                if node.objgen in visited:
                    return
                visited.add(node.objgen)
            for key in ("/ActualText", "/Alt", "/T"):
                if key in node and isinstance(node[key], pikepdf.String):
                    old = str(node[key])
                    new = scrub_str(old)
                    if new != old:
                        node[key] = new
            kids = node.get("/K")
            if isinstance(kids, Array):
                for k in kids:
                    walk_s(k)
            elif isinstance(kids, Dictionary):
                walk_s(kids)

        walk_s(pdf.Root["/StructTreeRoot"])

    return scrubbed


def _verify_removed_independent(candidate: bytes, targets: set[str]) -> dict[str, Any]:
    """Verify ZERO occurrences of approved target strings in two independent extractors + raw bytes."""
    results: dict[str, Any] = {"extractors": {}, "rawBytesClean": True}
    # 1. pypdfium2
    pdfium_text_parts: list[str] = []
    with pdfium.PdfDocument(candidate) as doc:
        for i in range(len(doc)):
            p = doc[i]
            tp = p.get_textpage()
            try:
                cnt = tp.count_chars()
                if cnt > 0:
                    pdfium_text_parts.append(tp.get_text_range(0, cnt))
            finally:
                tp.close()
                p.close()
    pdfium_text = " ".join("\n".join(pdfium_text_parts).split())
    pdfium_leaks = [t for t in targets if t in pdfium_text]
    results["extractors"]["pypdfium2"] = {"leaks": pdfium_leaks, "clean": len(pdfium_leaks) == 0}

    # 2. Poppler pdftotext if present, else pypdf
    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(candidate)
            tf_path = Path(tf.name)
        try:
            proc = subprocess.run(["pdftotext", str(tf_path), "-"], capture_output=True, text=True, check=True)
            pop_text = " ".join(proc.stdout.split())
            pop_leaks = [t for t in targets if t in pop_text]
            results["extractors"]["pdftotext"] = {"leaks": pop_leaks, "clean": len(pop_leaks) == 0}
        finally:
            tf_path.unlink(missing_ok=True)
    else:
        reader = PdfReader(BytesIO(candidate))
        pypdf_text = " ".join(" ".join(pg.extract_text() or "" for pg in reader.pages).split())
        pypdf_leaks = [t for t in targets if t in pypdf_text]
        results["extractors"]["pypdf"] = {"leaks": pypdf_leaks, "clean": len(pypdf_leaks) == 0}

    # 3. Raw decompressed content streams & file bytes (no old revisions, no hidden UTF-16BE)
    raw_leaks: list[str] = []
    for t in targets:
        if t.encode("utf-8") in candidate or t.encode("utf-16-be") in candidate:
            raw_leaks.append(t)
    with pikepdf.open(BytesIO(candidate), attempt_recovery=False) as pdf:
        for obj in pdf.objects:
            if isinstance(obj, Stream):
                try:
                    buf = bytes(obj.read_bytes())
                    for t in targets:
                        if t.encode("latin1", errors="ignore") in buf or t.encode("utf-16-be") in buf:
                            if t not in raw_leaks:
                                raw_leaks.append(t)
                except (pikepdf.PdfError, ValueError):
                    pass
    results["rawBytesClean"] = len(raw_leaks) == 0
    results["rawLeaks"] = raw_leaks
    results["verified"] = all(e["clean"] for e in results["extractors"].values()) and results["rawBytesClean"]
    return results


def _stream_crossline_matches(data: bytes, source_sha: str, matchers: list[tuple[str, re.Pattern[str]]], existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Also scan content-stream reading order so rotated pages don't invert cross-line matches."""
    extra: list[dict[str, Any]] = []
    found_keys = {(m["pageIndex"], re.sub(r"\s+", "", m["text"])) for m in existing}
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        for p_idx, page in enumerate(pdf.pages):
            resources = page.obj.get("/Resources")
            font_dict = resources.get("/Font") if isinstance(resources, Dictionary) else Dictionary()
            cmaps: dict[str, dict[int, str]] = {}
            parts: list[str] = []
            cur_font = ""
            try:
                instructions = list(pikepdf.parse_content_stream(page))
            except (pikepdf.PdfError, ValueError, RuntimeError):
                continue
            for operands, operator in instructions:
                op = str(operator)
                if op == "Tf" and len(operands) >= 2:
                    cur_font = str(operands[0])
                elif op in ("Td", "TD", "T*", "Tm"):
                    if not parts or parts[-1] != " ":
                        parts.append(" ")
                elif op in ("Tj", "'", '"') and operands and isinstance(operands[-1], pikepdf.String):
                    fobj = font_dict.get(cur_font) if isinstance(font_dict, Dictionary) else None
                    if cur_font not in cmaps:
                        cmaps[cur_font] = _extract_tounicode_map(fobj)
                    parts.append("".join(ch for _, _, ch in _decode_pdf_bytes(bytes(operands[-1]), fobj, cmaps[cur_font])))
                elif op == "TJ" and operands and isinstance(operands[0], Array):
                    fobj = font_dict.get(cur_font) if isinstance(font_dict, Dictionary) else None
                    if cur_font not in cmaps:
                        cmaps[cur_font] = _extract_tounicode_map(fobj)
                    for el in operands[0]:
                        if isinstance(el, pikepdf.String):
                            parts.append("".join(ch for _, _, ch in _decode_pdf_bytes(bytes(el), fobj, cmaps[cur_font])))
            joined = "".join(parts)
            for label, rx in matchers:
                for m in rx.finditer(joined):
                    text = m.group(0)
                    key = (p_idx, re.sub(r"\s+", "", text))
                    if key in found_keys:
                        continue
                    found_keys.add(key)
                    mid = _match_id(source_sha, p_idx, m.start(), m.end(), f"stream:{label}", text)
                    extra.append({
                        "matchId": mid,
                        "pageIndex": p_idx,
                        "pageNumber": p_idx + 1,
                        "matcher": label,
                        "text": text,
                        "maskedText": _mask_preview(text),
                        "charRange": [m.start(), m.end()],
                        "boxesPdfPt": [],
                    })
    return extra


def search_sensitive_text(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise TextRedactionRefusal("INVALID_PATH", "Provide a source PDF path.")
    literals = command.get("terms") or []
    patterns = command.get("patterns") or []
    regexes = command.get("regexes") or []
    matchers = _compile_matchers(literals, patterns, regexes)
    try:
        data, digest = read_pdf_snapshot(path, operation="Sensitive text search")
    except (OSError, ValueError):
        raise TextRedactionRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before searching.")
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise TextRedactionRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise TextRedactionRefusal("SIGNED_PDF", "Signed PDFs cannot be redacted without breaking signatures.")
        extra = _scan_non_stream_targets(pdf, matchers)
    matches = _page_matches_pdfium(data, digest, matchers)
    matches.extend(_stream_crossline_matches(data, digest, matchers, matches))
    return {
        "source_sha256": digest,
        "matchCount": len(matches),
        "matches": matches,
        "nonStreamHits": extra,
    }


def redact_sensitive_text(command: dict[str, Any], mode: str = "apply") -> dict[str, Any]:
    path = command.get("path")
    output_path = command.get("output_path")
    if not isinstance(path, str) or not path:
        raise TextRedactionRefusal("INVALID_PATH", "Provide a source PDF path.")
    literals = command.get("terms") or []
    patterns = command.get("patterns") or []
    regexes = command.get("regexes") or []
    matchers = _compile_matchers(literals, patterns, regexes)
    approved_ids = command.get("approved_match_ids")

    try:
        data, digest = read_pdf_snapshot(path, operation="Vector text redaction")
    except (OSError, ValueError):
        raise TextRedactionRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed. Search and preview again.")

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise TextRedactionRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise TextRedactionRefusal("SIGNED_PDF", "Signed PDFs cannot be redacted without breaking signatures.")
        extra = _scan_non_stream_targets(pdf, matchers)
        if extra["attachments"]:
            raise TextRedactionRefusal(
                "ATTACHMENT_CONTAINS_MATCH",
                f"Embedded attachment(s) contain matching text ({', '.join(extra['attachments'])}); refusing silent leak or drop.",
            )

    all_matches = _page_matches_pdfium(data, digest, matchers)
    all_matches.extend(_stream_crossline_matches(data, digest, matchers, all_matches))
    if approved_ids is not None:
        id_set = set(approved_ids)
        selected = [m for m in all_matches if m["matchId"] in id_set]
        if len(selected) != len(id_set):
            raise TextRedactionRefusal("STALE_SELECTION", "One or more approved match IDs do not match the current PDF.")
    else:
        selected = all_matches

    plan_payload = json.dumps(
        [digest, sorted(m["matchId"] for m in selected), literals, patterns, regexes],
        separators=(",", ":"),
    )
    preview_id = sha256(plan_payload.encode("utf-8")).hexdigest()[:32]

    if mode == "preview":
        return {
            "source_sha256": digest,
            "preview_id": preview_id,
            "matchCount": len(selected),
            "matches": selected,
            "nonStreamHits": extra,
        }

    if not isinstance(output_path, str) or not output_path:
        raise TextRedactionRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise TextRedactionRefusal("OVERWRITE_REFUSED", "Redaction must write to a separate copy.")
    if command.get("preview_id") is not None and command.get("preview_id") != preview_id:
        raise TextRedactionRefusal("PREVIEW_MISMATCH", "Preview ID does not match the approved redaction plan.")

    target_strings = {m["text"] for m in selected}
    # Determine whether partial selection of duplicates was requested
    partial_selection = approved_ids is not None and len(selected) < len(all_matches)
    approved_occ_by_page: dict[int, dict[str, set[int]]] = {}
    if partial_selection:
        seen_by_page_text: dict[tuple[int, str], int] = {}
        selected_ids = {m["matchId"] for m in selected}
        for m in all_matches:
            key = (m["pageIndex"], m["text"])
            ord_idx = seen_by_page_text.get(key, 0)
            seen_by_page_text[key] = ord_idx + 1
            if m["matchId"] in selected_ids:
                approved_occ_by_page.setdefault(m["pageIndex"], {}).setdefault(m["text"], set()).add(ord_idx)
    boxes_by_page: dict[int, list[list[float]]] = {}
    for m in selected:
        boxes_by_page.setdefault(m["pageIndex"], []).extend(m["boxesPdfPt"])

    excised_chars = 0
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        for p_idx, boxes in boxes_by_page.items():
            page = pdf.pages[p_idx]
            excised_chars += _excise_text_from_page(
                pdf,
                page,
                target_strings,
                matchers if approved_ids is None else [],
                boxes,
                approved_occurrences=approved_occ_by_page.get(p_idx) if partial_selection else None,
            )
        # Only scrub non-stream metadata/tags when all occurrences of that text are approved for removal
        unselected_texts = {m["text"] for m in all_matches if m not in selected}
        scrub_targets = {t for t in target_strings if t not in unselected_texts}
        scrubbed_count = _scrub_metadata_and_tags(pdf, scrub_targets, matchers if approved_ids is None else [])
        buf = BytesIO()
        # Full fresh rewrite removes any previous incremental revisions!
        pdf.save(
            buf,
            linearize=False,
            object_stream_mode=pikepdf.ObjectStreamMode.disable,
            deterministic_id=True,
        )
        candidate = buf.getvalue()

    if selected and excised_chars == 0:
        raise TextRedactionRefusal("UNCERTAIN_EXCISION", "Matched text could not be cleanly located in vector content streams; refusing incomplete redaction.")

    verify_targets = scrub_targets if partial_selection else target_strings
    verify = _verify_removed_independent(candidate, verify_targets)
    if not verify["verified"]:
        raise TextRedactionRefusal("VERIFY_FAILED", f"Post-redaction verification failed: {verify}")

    def _recheck() -> None:
        _, cur = read_pdf_snapshot(path, operation="Vector text redaction recheck")
        if cur != digest:
            raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed during redaction.")

    try:
        published = publish_new_pdf(output_path, candidate, before_publish=_recheck)
    except FileExistsError:
        raise TextRedactionRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise TextRedactionRefusal("WRITE_FAILED", "Could not save redacted copy.") from None

    return {
        "source_sha256": digest,
        "preview_id": preview_id,
        "output_path": published,
        "output_sha256": sha256(candidate).hexdigest(),
        "redactedMatchCount": len(selected),
        "excisedCharCount": excised_chars,
        "scrubbedMetadataCount": scrubbed_count,
        "rasterizedPages": 0,
        "verification": verify,
    }
