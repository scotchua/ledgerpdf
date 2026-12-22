"""Phase 1: Professional PDF optimization, space-usage analyzer, dedup, and 6 profiles (Milestones 1-15)."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image

from .common import (
    ProductionRefusal,
    compute_image_similarity,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    publish_output_pdf,
    read_snapshot,
    refuse_if_signed,
    render_page_rgb,
    save_pdf_bytes,
)

# Milestone 15: 6 standard production optimization profiles
OPTIMIZATION_PROFILES: dict[str, dict[str, Any]] = {
    "smallest": {
        "label": "Smallest File",
        "description": "Aggressive downsampling and JPEG compression for minimal transfer size.",
        "colorDpi": 96,
        "grayDpi": 96,
        "monoDpi": 150,
        "jpegQuality": 55,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": True,
        "cleanMetadata": True,
        "cleanThumbnails": True,
        "monochromeMode": False,
    },
    "email": {
        "label": "Email",
        "description": "Balanced size and crisp legibility for client email attachments.",
        "colorDpi": 150,
        "grayDpi": 150,
        "monoDpi": 200,
        "jpegQuality": 72,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": True,
        "cleanMetadata": False,
        "cleanThumbnails": True,
        "monochromeMode": False,
    },
    "screen": {
        "label": "Screen",
        "description": "Optimized for interactive monitor viewing and fast scrolling.",
        "colorDpi": 144,
        "grayDpi": 144,
        "monoDpi": 200,
        "jpegQuality": 78,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": True,
        "cleanMetadata": False,
        "cleanThumbnails": True,
        "monochromeMode": False,
    },
    "office": {
        "label": "Office",
        "description": "High legibility for office printers, spreadsheets, and workpapers.",
        "colorDpi": 200,
        "grayDpi": 200,
        "monoDpi": 300,
        "jpegQuality": 85,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": True,
        "cleanMetadata": False,
        "cleanThumbnails": True,
        "monochromeMode": False,
    },
    "print": {
        "label": "Print",
        "description": "Near-lossless high-resolution output preserving fine rules and figures.",
        "colorDpi": 300,
        "grayDpi": 300,
        "monoDpi": 600,
        "jpegQuality": 92,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": True,
        "cleanMetadata": False,
        "cleanThumbnails": False,
        "monochromeMode": False,
    },
    "archive": {
        "label": "Archive",
        "description": "Lossless-only structural cleanup preserving all pixels, metadata, and provenance.",
        "colorDpi": None,
        "grayDpi": None,
        "monoDpi": None,
        "jpegQuality": None,
        "dedupImages": True,
        "dedupFonts": True,
        "losslessRecompress": True,
        "removeUnreachable": True,
        "optimizeObjectStreams": False,
        "cleanMetadata": False,
        "cleanThumbnails": False,
        "monochromeMode": False,
    },
}


def _stream_raw_len(obj: Any) -> int:
    try:
        if isinstance(obj, Stream):
            return len(bytes(obj.read_raw_bytes()))
    except Exception:
        pass
    return 0


def _font_program_stream(font_dict: Dictionary) -> tuple[Name, Stream] | None:
    desc = font_dict.get("/FontDescriptor")
    if not isinstance(desc, Dictionary):
        descs = font_dict.get("/DescendantFonts")
        if isinstance(descs, Array) and len(descs) > 0 and isinstance(descs[0], Dictionary):
            desc = descs[0].get("/FontDescriptor")
    if not isinstance(desc, Dictionary):
        return None
    for key in (Name("/FontFile2"), Name("/FontFile3"), Name("/FontFile")):
        s = desc.get(key)
        if isinstance(s, Stream):
            return key, s
    return None


def _image_signature(img_obj: Stream) -> dict[str, Any]:
    """Compute structural + pixel signature for an image XObject."""
    w = int(img_obj.get("/Width", 0))
    h = int(img_obj.get("/Height", 0))
    bpc = int(img_obj.get("/BitsPerComponent", 8)) if isinstance(img_obj.get("/BitsPerComponent", 8), int) else 8
    cs = str(img_obj.get("/ColorSpace", ""))
    has_smask = img_obj.get("/SMask") is not None
    raw_len = _stream_raw_len(img_obj)
    try:
        raw_bytes = bytes(img_obj.read_raw_bytes())
        raw_hash = sha256(raw_bytes).hexdigest()
    except Exception:
        raw_hash = ""
    pixel_hash = raw_hash
    try:
        if not has_smask and not img_obj.get("/ImageMask", False):
            pil = pikepdf.PdfImage(img_obj).as_pil_image()
            pixel_hash = sha256(f"{pil.mode}:{pil.size[0]}x{pil.size[1]}:".encode("ascii") + pil.tobytes()).hexdigest()
    except Exception:
        pass
    return {
        "width": w,
        "height": h,
        "bpc": bpc,
        "colorSpace": cs,
        "hasSMask": has_smask,
        "rawBytes": raw_len,
        "rawHash": raw_hash,
        "pixelHash": pixel_hash,
    }


def _collect_reachable_objgens(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    """BFS from trailer root/info to identify reachable indirect objects."""
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [pdf.Root]
    if "/Info" in pdf.trailer:
        stack.append(pdf.trailer["/Info"])
    while stack:
        node = stack.pop()
        try:
            og = node.objgen
        except Exception:
            og = (0, 0)
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        if isinstance(node, Dictionary):
            for _k, v in node.items():
                if v is not None and isinstance(v, (Dictionary, Array, Stream)):
                    stack.append(v)
        elif isinstance(node, Stream):
            for _k, v in node.stream_dict.items():
                if v is not None and isinstance(v, (Dictionary, Array, Stream)):
                    stack.append(v)
        elif isinstance(node, Array):
            for v in node:
                if v is not None and isinstance(v, (Dictionary, Array, Stream)):
                    stack.append(v)
    return seen


def analyze_space_usage(pdf_path: str | Path) -> dict[str, Any]:
    """Milestones 1, 2, 3, 5, 12: Comprehensive PDF space-usage analyzer."""
    data, digest = read_snapshot(pdf_path, operation="Space usage analysis")
    with open_pdf_bytes(data) as pdf:
        total_bytes = len(data)
        cat_bytes: dict[str, int] = defaultdict(int)
        page_reports: list[dict[str, Any]] = []
        image_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        font_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen_stream_ogs: set[tuple[int, int]] = set()
        thumbnail_count = 0
        thumbnail_bytes = 0

        for idx, page in enumerate(pdf.pages):
            p_content_bytes = 0
            p_image_bytes = 0
            p_font_bytes = 0
            p_thumb_bytes = 0
            contents = page.obj.get("/Contents")
            if isinstance(contents, Stream):
                p_content_bytes += _stream_raw_len(contents)
            elif isinstance(contents, Array):
                for c in contents:
                    p_content_bytes += _stream_raw_len(c)
            thumb = page.obj.get("/Thumb")
            if isinstance(thumb, Stream):
                thumbnail_count += 1
                tb = _stream_raw_len(thumb)
                p_thumb_bytes += tb
                thumbnail_bytes += tb

            res = page.obj.get("/Resources")
            if isinstance(res, Dictionary):
                xo = res.get("/XObject")
                if isinstance(xo, Dictionary):
                    for name, obj in xo.items():
                        if isinstance(obj, Stream) and obj.get("/Subtype") == Name("/Image"):
                            sig = _image_signature(obj)
                            p_image_bytes += sig["rawBytes"]
                            og = obj.objgen
                            image_groups[sig["pixelHash"]].append({
                                "page": idx + 1,
                                "name": str(name),
                                "objgen": list(og),
                                "rawBytes": sig["rawBytes"],
                                "width": sig["width"],
                                "height": sig["height"],
                                "colorSpace": sig["colorSpace"],
                                "hasSMask": sig["hasSMask"],
                            })
                            if og not in seen_stream_ogs:
                                seen_stream_ogs.add(og)
                                cat_bytes["images"] += sig["rawBytes"]
                fonts = res.get("/Font")
                if isinstance(fonts, Dictionary):
                    for name, fobj in fonts.items():
                        if not isinstance(fobj, Dictionary):
                            continue
                        fp = _font_program_stream(fobj)
                        if fp is not None:
                            _fkey, fstream = fp
                            flen = _stream_raw_len(fstream)
                            p_font_bytes += flen
                            try:
                                fhash = sha256(bytes(fstream.read_raw_bytes())).hexdigest()
                            except Exception:
                                fhash = ""
                            og = fstream.objgen
                            base_font = str(fobj.get("/BaseFont", name))
                            if fhash:
                                font_groups[fhash].append({
                                    "page": idx + 1,
                                    "name": str(name),
                                    "baseFont": base_font,
                                    "objgen": list(og),
                                    "rawBytes": flen,
                                })
                            if og not in seen_stream_ogs:
                                seen_stream_ogs.add(og)
                                cat_bytes["fonts"] += flen
            cat_bytes["contentStreams"] += p_content_bytes
            cat_bytes["thumbnails"] += p_thumb_bytes
            page_reports.append({
                "page": idx + 1,
                "contentStreamBytes": p_content_bytes,
                "imageBytes": p_image_bytes,
                "fontBytes": p_font_bytes,
                "thumbnailBytes": p_thumb_bytes,
                "totalReferencedBytes": p_content_bytes + p_image_bytes + p_font_bytes + p_thumb_bytes,
            })

        # Metadata bytes
        meta = pdf.Root.get("/Metadata")
        if isinstance(meta, Stream):
            cat_bytes["metadata"] = _stream_raw_len(meta)

        # Embedded files (including LedgerPDF sessions)
        ef_names = pdf.Root.get("/Names")
        if isinstance(ef_names, Dictionary):
            ef_tree = ef_names.get("/EmbeddedFiles")
            if isinstance(ef_tree, Dictionary):
                for item in ef_tree.get("/Names", []) if isinstance(ef_tree.get("/Names"), Array) else []:
                    if isinstance(item, Dictionary):
                        ef = item.get("/EF")
                        if isinstance(ef, Dictionary) and isinstance(ef.get("/F"), Stream):
                            cat_bytes["embeddedFiles"] += _stream_raw_len(ef["/F"])

        # Annotations
        for page in pdf.pages:
            for a in page.obj.get("/Annots", []) or []:
                if isinstance(a, Dictionary):
                    ap = a.get("/AP")
                    if isinstance(ap, Dictionary) and isinstance(ap.get("/N"), Stream):
                        cat_bytes["annotations"] += _stream_raw_len(ap["/N"])

        known_sum = sum(cat_bytes.values())
        cat_bytes["structureAndOverhead"] = max(0, total_bytes - known_sum)

        # Duplicate image detection (distinct indirect objects sharing identical pixel hash)
        dup_images: list[dict[str, Any]] = []
        dup_image_savings = 0
        for h, occs in image_groups.items():
            distinct_ogs = {tuple(o["objgen"]) for o in occs}
            if len(distinct_ogs) > 1:
                unique_bytes = [o["rawBytes"] for o in occs]
                savings = sum(unique_bytes) - min(unique_bytes) if len(distinct_ogs) == len(occs) else (len(distinct_ogs) - 1) * min(unique_bytes)
                dup_image_savings += max(0, savings)
                dup_images.append({
                    "pixelHash": h[:16],
                    "distinctObjects": len(distinct_ogs),
                    "occurrences": len(occs),
                    "estimatedSavingsBytes": max(0, savings),
                    "sample": occs[:5],
                })

        # Duplicate font program detection (distinct font stream objects sharing identical bytes)
        dup_fonts: list[dict[str, Any]] = []
        dup_font_savings = 0
        for h, occs in font_groups.items():
            distinct_ogs = {tuple(o["objgen"]) for o in occs}
            if len(distinct_ogs) > 1:
                min_b = min(o["rawBytes"] for o in occs)
                savings = (len(distinct_ogs) - 1) * min_b
                dup_font_savings += max(0, savings)
                dup_fonts.append({
                    "fontHash": h[:16],
                    "distinctObjects": len(distinct_ogs),
                    "occurrences": len(occs),
                    "estimatedSavingsBytes": max(0, savings),
                    "baseFonts": sorted({o["baseFont"] for o in occs}),
                })

        reachable = _collect_reachable_objgens(pdf)
        total_indirect = 0
        unreachable_count = 0
        for obj in pdf.objects:
            og = obj.objgen
            if og != (0, 0):
                total_indirect += 1
                if og not in reachable:
                    unreachable_count += 1

        from .common import detect_signatures
        sig_info = detect_signatures(pdf)
        return {
            "sourceSha256": digest,
            "totalBytes": total_bytes,
            "pageCount": len(pdf.pages),
            "categories": dict(cat_bytes),
            "pages": page_reports,
            "duplicateImages": dup_images,
            "duplicateImageGroups": len(dup_images),
            "duplicateImageSavingsBytes": dup_image_savings,
            "duplicateFonts": dup_fonts,
            "duplicateFontSavingsBytes": dup_font_savings,
            "thumbnailCount": thumbnail_count,
            "thumbnailBytes": thumbnail_bytes,
            "totalIndirectObjects": total_indirect,
            "unreachableObjectCount": unreachable_count,
            "signatures": {"present": bool(sig_info["signed"]), **sig_info},
            "hasEmbeddedSession": has_embedded_session(pdf),
            "pdfVersion": str(pdf.pdf_version),
        }


def _is_default_decode(obj: Stream) -> bool:
    """P4/P8: Return True only if /Decode is absent or standard identity [0, 1, ...]."""
    dec = obj.get("/Decode")
    if dec is None:
        return True
    try:
        vals = [float(x) for x in dec]
    except Exception:
        return False
    if len(vals) < 2 or len(vals) % 2 != 0:
        return False
    return all(abs(vals[i] - 0.0) < 1e-6 and abs(vals[i + 1] - 1.0) < 1e-6 for i in range(0, len(vals), 2))


def _image_must_be_preserved_verbatim(obj: Stream) -> bool:
    """P4/P8: Images with non-default /Decode, /OC layer, /SMask, /Mask, /ImageMask, or >8 bpc stay byte-for-byte."""
    if obj.get("/SMask") is not None or obj.get("/Mask") is not None or bool(obj.get("/ImageMask", False)):
        return True
    if obj.get("/OC") is not None:
        return True
    if not _is_default_decode(obj):
        return True
    bpc = obj.get("/BitsPerComponent", 8)
    try:
        if int(bpc) > 8:
            return True
    except Exception:
        return True
    return False


def _deduplicate_images(pdf: pikepdf.Pdf) -> int:
    """Milestone 4 / P8: Deduplicate structurally equivalent image XObjects safely without merging /OC, /Decode, or masks."""
    canonical_by_hash: dict[str, Stream] = {}
    replaced = 0
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if not isinstance(res, Dictionary):
            continue
        xo = res.get("/XObject")
        if not isinstance(xo, Dictionary):
            continue
        for name in list(xo.keys()):
            obj = xo.get(name)
            if not isinstance(obj, Stream) or obj.get("/Subtype") != Name("/Image"):
                continue
            if _image_must_be_preserved_verbatim(obj):
                continue
            sig = _image_signature(obj)
            key = f"{sig['pixelHash']}:{sig['width']}x{sig['height']}:{sig['colorSpace']}:{sig['bpc']}"
            if not sig["pixelHash"]:
                continue
            canon = canonical_by_hash.get(key)
            if canon is None:
                canonical_by_hash[key] = obj
            elif obj.objgen != canon.objgen:
                xo[name] = canon
                replaced += 1
    return replaced


def _consolidate_fonts(pdf: pikepdf.Pdf) -> int:
    """Milestone 6: Consolidate duplicate embedded font program streams sharing identical SHA-256."""
    canonical_stream: dict[str, Stream] = {}
    consolidated = 0
    seen_descs: set[tuple[int, int]] = set()
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if not isinstance(res, Dictionary):
            continue
        fonts = res.get("/Font")
        if not isinstance(fonts, Dictionary):
            continue
        for _name, fobj in fonts.items():
            if not isinstance(fobj, Dictionary):
                continue
            desc = fobj.get("/FontDescriptor")
            if not isinstance(desc, Dictionary):
                descs = fobj.get("/DescendantFonts")
                if isinstance(descs, Array) and len(descs) > 0 and isinstance(descs[0], Dictionary):
                    desc = descs[0].get("/FontDescriptor")
            if not isinstance(desc, Dictionary):
                continue
            if desc.objgen != (0, 0):
                if desc.objgen in seen_descs:
                    continue
                seen_descs.add(desc.objgen)
            for key in (Name("/FontFile2"), Name("/FontFile3"), Name("/FontFile")):
                fstream = desc.get(key)
                if not isinstance(fstream, Stream):
                    continue
                try:
                    fhash = f"{key}:" + sha256(bytes(fstream.read_raw_bytes())).hexdigest()
                except Exception:
                    continue
                canon = canonical_stream.get(fhash)
                if canon is None:
                    canonical_stream[fhash] = fstream
                elif fstream.objgen != canon.objgen:
                    desc[key] = canon
                    consolidated += 1
    return consolidated


def _target_dimensions(w: int, h: int, page_box: list[float], target_dpi: int) -> tuple[int, int] | None:
    pw_pt = max(1.0, page_box[2] - page_box[0])
    ph_pt = max(1.0, page_box[3] - page_box[1])
    cur_dpi_x = w / (pw_pt / 72.0)
    cur_dpi_y = h / (ph_pt / 72.0)
    cur_dpi = max(cur_dpi_x, cur_dpi_y)
    if cur_dpi <= target_dpi * 1.15:
        return None
    scale = target_dpi / cur_dpi
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    if nw >= w and nh >= h:
        return None
    return nw, nh


def _optimize_images(
    pdf: pikepdf.Pdf,
    *,
    color_dpi: int | None,
    gray_dpi: int | None,
    mono_dpi: int | None,
    jpeg_quality: int | None,
    lossless_recompress: bool,
    monochrome_mode: bool,
) -> dict[str, int]:
    """Milestones 7-11: Downsample color/gray/mono, JPEG quality, and lossless recompression."""
    stats = {"downsampled": 0, "jpegRecompressed": 0, "losslessRecompressed": 0, "monochromeConverted": 0}
    seen_ogs: set[tuple[int, int]] = set()
    replaced_by_og: dict[tuple[int, int], Stream] = {}
    is_archive_lossless = (color_dpi is None and gray_dpi is None and mono_dpi is None and jpeg_quality is None and not monochrome_mode)
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if not isinstance(res, Dictionary):
            continue
        xo = res.get("/XObject")
        if not isinstance(xo, Dictionary):
            continue
        box = [float(x) for x in page.obj.get("/MediaBox", [0, 0, 612, 792])]
        for name in list(xo.keys()):
            obj = xo.get(name)
            if not isinstance(obj, Stream) or obj.get("/Subtype") != Name("/Image"):
                continue
            og = obj.objgen
            if og != (0, 0) and og in replaced_by_og:
                xo[name] = replaced_by_og[og]
                continue
            if og != (0, 0) and og in seen_ogs:
                continue
            seen_ogs.add(og)
            if _image_must_be_preserved_verbatim(obj):
                continue
            cs = obj.get("/ColorSpace")
            if cs not in (Name("/DeviceRGB"), Name("/DeviceGray")):
                continue
            bpc = int(obj.get("/BitsPerComponent", 8)) if isinstance(obj.get("/BitsPerComponent", 8), int) else 8
            preserved_img_keys = {
                k: obj.get(k)
                for k in (Name("/OC"), Name("/Decode"), Name("/Interpolate"), Name("/Intent"))
                if k in obj
            }
            if is_archive_lossless and not lossless_recompress:
                continue
            if is_archive_lossless and bpc == 8 and cs == Name("/DeviceGray"):
                # P4: Archive profile must never alter 8-bit grayscale images
                continue
            if not (monochrome_mode or (bpc == 1 and cs == Name("/DeviceGray"))) and jpeg_quality is None and not lossless_recompress and color_dpi is None and gray_dpi is None:
                continue
            try:
                pil = pikepdf.PdfImage(obj).as_pil_image()
            except Exception:
                continue
            orig_bytes = _stream_raw_len(obj)
            w, h = pil.size
            changed = False

            if monochrome_mode or (bpc == 1 and cs == Name("/DeviceGray")):
                if mono_dpi is not None:
                    td = _target_dimensions(w, h, box, mono_dpi)
                    if td is not None:
                        pil = pil.resize(td, Image.Resampling.LANCZOS)
                        stats["downsampled"] += 1
                        changed = True
                if monochrome_mode and pil.mode != "1":
                    gray = pil.convert("L")
                    arr = np.asarray(gray, dtype=np.uint8)
                    thresh = int(np.clip(np.mean(arr) - 18, 90, 210))
                    bw = (arr > thresh).astype(np.uint8) * 255
                    pil = Image.fromarray(bw, mode="L").convert("1", dither=Image.Dither.NONE)
                    stats["monochromeConverted"] += 1
                    changed = True
                raw_1bit = pil.convert("1").tobytes()
                import zlib
                comp = zlib.compress(raw_1bit, level=9)
                if changed or len(comp) < orig_bytes:
                    new_s = pdf.make_stream(comp)
                    new_s[Name("/Type")] = Name("/XObject")
                    new_s[Name("/Subtype")] = Name("/Image")
                    new_s[Name("/Width")] = pil.size[0]
                    new_s[Name("/Height")] = pil.size[1]
                    new_s[Name("/ColorSpace")] = Name("/DeviceGray")
                    new_s[Name("/BitsPerComponent")] = 1
                    new_s[Name("/Filter")] = Name("/FlateDecode")
                    for pk, pv in preserved_img_keys.items():
                        new_s[pk] = pv
                    xo[name] = new_s
                    if og != (0, 0):
                        replaced_by_og[og] = new_s
                    if not changed:
                        stats["losslessRecompressed"] += 1
                continue

            is_gray = cs == Name("/DeviceGray") or pil.mode == "L"
            target_dpi = gray_dpi if is_gray else color_dpi
            if target_dpi is not None:
                td = _target_dimensions(w, h, box, target_dpi)
                if td is not None:
                    pil = pil.resize(td, Image.Resampling.LANCZOS)
                    stats["downsampled"] += 1
                    changed = True

            if jpeg_quality is not None:
                jbuf = BytesIO()
                save_mode = "L" if is_gray else "RGB"
                pil.convert(save_mode).save(jbuf, format="JPEG", quality=int(jpeg_quality), optimize=True)
                jbytes = jbuf.getvalue()
                if changed or len(jbytes) < orig_bytes:
                    new_s = pdf.make_stream(jbytes)
                    new_s[Name("/Type")] = Name("/XObject")
                    new_s[Name("/Subtype")] = Name("/Image")
                    new_s[Name("/Width")] = pil.size[0]
                    new_s[Name("/Height")] = pil.size[1]
                    new_s[Name("/ColorSpace")] = Name("/DeviceGray") if is_gray else Name("/DeviceRGB")
                    new_s[Name("/BitsPerComponent")] = 8
                    new_s[Name("/Filter")] = Name("/DCTDecode")
                    for pk, pv in preserved_img_keys.items():
                        new_s[pk] = pv
                    xo[name] = new_s
                    if og != (0, 0):
                        replaced_by_og[og] = new_s
                    stats["jpegRecompressed"] += 1
            elif lossless_recompress:
                import zlib
                mode = "L" if is_gray else "RGB"
                raw_px = pil.convert(mode).tobytes()
                comp = zlib.compress(raw_px, level=9)
                if changed or len(comp) < orig_bytes:
                    new_s = pdf.make_stream(comp)
                    new_s[Name("/Type")] = Name("/XObject")
                    new_s[Name("/Subtype")] = Name("/Image")
                    new_s[Name("/Width")] = pil.size[0]
                    new_s[Name("/Height")] = pil.size[1]
                    new_s[Name("/ColorSpace")] = Name("/DeviceGray") if is_gray else Name("/DeviceRGB")
                    new_s[Name("/BitsPerComponent")] = 8
                    new_s[Name("/Filter")] = Name("/FlateDecode")
                    for pk, pv in preserved_img_keys.items():
                        new_s[pk] = pv
                    xo[name] = new_s
                    if og != (0, 0):
                        replaced_by_og[og] = new_s
                    stats["losslessRecompressed"] += 1
    return stats


def _recompress_content_streams(pdf: pikepdf.Pdf) -> int:
    """Milestone 13: Recompress uncompressed or lightly compressed content streams with Flate level 9."""
    import zlib
    recompressed = 0
    for page in pdf.pages:
        contents = page.obj.get("/Contents")
        streams: list[Stream] = []
        if isinstance(contents, Stream):
            streams = [contents]
        elif isinstance(contents, Array):
            streams = [c for c in contents if isinstance(c, Stream)]
        for s in streams:
            try:
                raw_old = bytes(s.read_raw_bytes())
                decoded = bytes(s.read_bytes())
                comp = zlib.compress(decoded, level=9)
                if len(comp) + 8 < len(raw_old):
                    s.write(comp, filter=Name("/FlateDecode"))
                    recompressed += 1
            except Exception:
                continue
    return recompressed


def optimize_pdf(
    source_path: str | Path,
    output_path: str | Path,
    *,
    profile: str = "email",
    options: dict[str, Any] | None = None,
    expected_sha256: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Optimize a PDF into a new copy using one of 6 profiles or explicit overrides."""
    if profile not in OPTIMIZATION_PROFILES:
        raise ProductionRefusal("INVALID_PROFILE", f"Unknown optimization profile: {profile!r}")
    cfg = dict(OPTIMIZATION_PROFILES[profile])
    if options:
        alias_map = {
            "deduplicateImages": "dedupImages",
            "removeOrphans": "removeUnreachable",
            "objectStreams": "optimizeObjectStreams",
        }
        norm_opts = {alias_map.get(k, k): v for k, v in options.items()}
        for k in (
            "colorDpi", "grayDpi", "monoDpi", "jpegQuality", "dedupImages", "dedupFonts",
            "losslessRecompress", "removeUnreachable", "optimizeObjectStreams",
            "cleanMetadata", "cleanThumbnails", "monochromeMode",
        ):
            if k in norm_opts:
                cfg[k] = norm_opts[k]

    src_data, src_sha = read_snapshot(source_path, expected_sha256=expected_sha256, operation="PDF optimization")
    with open_pdf_bytes(src_data) as pdf:
        refuse_if_signed(pdf, "optimization")
        before_text = extract_all_text(src_data)
        had_session = has_embedded_session(pdf)
        before_analysis = {
            "bytes": len(src_data),
            "pageCount": len(pdf.pages),
            "hasEmbeddedSession": had_session,
        }

        deduped_images = _deduplicate_images(pdf) if cfg["dedupImages"] else 0
        consolidated_fonts = _consolidate_fonts(pdf) if cfg["dedupFonts"] else 0
        img_stats = _optimize_images(
            pdf,
            color_dpi=cfg["colorDpi"],
            gray_dpi=cfg["grayDpi"],
            mono_dpi=cfg["monoDpi"],
            jpeg_quality=cfg["jpegQuality"],
            lossless_recompress=bool(cfg["losslessRecompress"]),
            monochrome_mode=bool(cfg["monochromeMode"]),
        )
        recompressed_streams = _recompress_content_streams(pdf)

        thumbs_removed = 0
        if cfg["cleanThumbnails"]:
            for page in pdf.pages:
                if "/Thumb" in page.obj:
                    del page.obj["/Thumb"]
                    thumbs_removed += 1

        meta_cleaned = False
        metadata_removed: list[str] = []
        metadata_kept: list[str] = []
        if cfg["cleanMetadata"]:
            if "/Metadata" in pdf.Root:
                del pdf.Root["/Metadata"]
                meta_cleaned = True
                metadata_removed.append("XMP")
            if "/Info" in pdf.trailer:
                info = pdf.trailer["/Info"]
                if isinstance(info, Dictionary):
                    for k in list(info.keys()):
                        if k != Name("/Title"):
                            del info[k]
                            meta_cleaned = True
                            metadata_removed.append(str(k).lstrip("/"))
                        else:
                            metadata_kept.append("Title")
            if "/PieceInfo" in pdf.Root:
                metadata_kept.append("PieceInfo")
            if any("/Metadata" in pg.obj for pg in pdf.pages):
                metadata_kept.append("PageXMP")

        removed_unreachable = 0
        if cfg["removeUnreachable"]:
            reachable = _collect_reachable_objgens(pdf)
            for obj in list(pdf.objects):
                if obj is None:
                    continue
                try:
                    og = obj.objgen
                except Exception:
                    continue
                if og != (0, 0) and og not in reachable:
                    removed_unreachable += 1
            pdf.remove_unreferenced_resources()

        out_bytes = save_pdf_bytes(
            pdf,
            object_streams=bool(cfg["optimizeObjectStreams"]),
            compress_streams=True,
        )

    # Verify text & session preservation + visual similarity on page 1
    after_text = extract_all_text(out_bytes)
    text_preserved = (
        [t.strip() for t in before_text] == [t.strip() for t in after_text]
    )
    with open_pdf_bytes(out_bytes) as out_pdf:
        session_preserved = (not had_session) or has_embedded_session(out_pdf)
    if had_session and not session_preserved:
        raise ProductionRefusal("SESSION_LOST", "Optimization would have damaged the embedded LedgerPDF session.")

    visual_p1 = compute_image_similarity(
        render_page_rgb(src_data, 0, dpi=96),
        render_page_rgb(out_bytes, 0, dpi=96),
    )

    savings = len(src_data) - len(out_bytes)
    savings_pct = round((savings / len(src_data) * 100.0), 2) if src_data else 0.0
    not_smaller = len(out_bytes) >= len(src_data)
    result: dict[str, Any] = {
        "profile": profile,
        "profileLabel": OPTIMIZATION_PROFILES[profile]["label"],
        "qualityTradeoff": OPTIMIZATION_PROFILES[profile]["description"],
        "sourceSha256": src_sha,
        "beforeBytes": len(src_data),
        "afterBytes": len(out_bytes),
        "savingsBytes": savings,
        "savingsPercent": savings_pct,
        "notSmaller": not_smaller,
        "recommendedOriginal": not_smaller,
        "sizeNotice": "Optimized output is not smaller than the original; keeping the original file is recommended." if not_smaller else None,
        "deduplicatedImages": deduped_images,
        "consolidatedFonts": consolidated_fonts,
        "imageStats": img_stats,
        "recompressedContentStreams": recompressed_streams,
        "thumbnailsRemoved": thumbs_removed,
        "metadataCleaned": meta_cleaned,
        "metadataRemoved": sorted(set(metadata_removed)),
        "metadataKept": sorted(set(metadata_kept)),
        "unreachableObjectsDetected": removed_unreachable,
        "searchableTextPreserved": text_preserved,
        "sessionPreserved": session_preserved,
        "visualComparisonPage1": visual_p1,
        "dryRun": dry_run,
    }
    if not dry_run:
        pub = publish_output_pdf(
            output_path,
            out_bytes,
            expected_source_path=source_path,
            expected_source_sha256=src_sha,
        )
        result.update(pub)
    return result
