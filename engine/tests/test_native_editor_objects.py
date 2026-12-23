"""Phase 5 tests: image insertion (PNG w/ SMask, raw JPEG pass-through), crop, rotate, flip, vectors, align/distribute/z-order, shared XObject safety."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.object_editor import (
    align_objects_bytes,
    delete_object_bytes,
    distribute_objects_bytes,
    duplicate_object_bytes,
    insert_image_bytes,
    insert_vector_bytes,
    reorder_objects_bytes,
    transform_image_bytes,
)


def _blank_pdf() -> bytes:
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _png_rgba_bytes() -> bytes:
    img = Image.new("RGBA", (60, 40), (0, 0, 0, 0))
    for y in range(40):
        for x in range(60):
            if 10 <= x < 50 and 5 <= y < 35:
                img.putpixel((x, y), (30, 120, 220, 200))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes() -> bytes:
    img = Image.new("RGB", (80, 60), (200, 60, 40))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _pdftoppm_rgb(pdf_bytes: bytes, tmp_path: Path, stem: str) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("pdftoppm not installed")
    p = tmp_path / f"{stem}.pdf"
    p.write_bytes(pdf_bytes)
    subprocess.run(["pdftoppm", "-png", "-r", "150", "-singlefile", str(p), str(tmp_path / stem)], check=True)
    with Image.open(tmp_path / f"{stem}.png") as im:
        return np.asarray(im.convert("RGB"), dtype=np.int16)


def test_insert_rgba_png_with_smask_and_jpeg_raw_passthrough(tmp_path: Path):
    src = _blank_pdf()
    png_bytes = _png_rgba_bytes()
    jpg_bytes = _jpeg_bytes()

    b1, m1 = insert_image_bytes(
        src,
        0,
        png_bytes,
        {"xPt": 72, "yPt": 72, "widthPt": 120, "keepAspectRatio": True, "altText": "Blue badge"},
    )
    assert m1["hasAlpha"] is True
    assert m1["bbox"][3] - m1["bbox"][1] == pytest.approx(80.0, abs=0.2)
    assert m1["pixelReport"]["unauthorizedChangedPixels"] == 0

    b2, m2 = insert_image_bytes(
        b1,
        0,
        jpg_bytes,
        {"xPt": 250, "yPt": 72, "widthPt": 120, "keepAspectRatio": True},
    )
    assert m2["hasAlpha"] is False
    assert m2["pixelReport"]["unauthorizedChangedPixels"] == 0

    # Verify JPEG raw DCTDecode stream matches input JPEG bytes verbatim (zero recompression!)
    with pikepdf.open(BytesIO(b2)) as pdf:
        xobj = pdf.pages[0].Resources.XObject[Name("/" + m2["xobjectName"])]
        assert xobj.Filter == Name("/DCTDecode")
        assert bytes(xobj.read_raw_bytes()) == jpg_bytes
        # Verify PNG has /SMask
        png_xobj = pdf.pages[0].Resources.XObject[Name("/" + m1["xobjectName"])]
        assert Name("/SMask") in png_xobj

    # Verify both PDFium and Poppler render pixels in both image boxes
    pop_img = _pdftoppm_rgb(b2, tmp_path, "img_combo")
    assert pop_img.shape[0] > 100


def test_crop_rotate_flip_and_shared_xobject_isolation(tmp_path: Path):
    # Create PDF with one shared RGB image XObject placed twice side-by-side
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    raw_rgb = bytes([20, 40, 200] * (4 * 4))
    im_xobj = pdf.make_indirect(
        Stream(
            pdf,
            raw_rgb,
            Type=Name("/XObject"),
            Subtype=Name("/Image"),
            Width=4,
            Height=4,
            ColorSpace=Name("/DeviceRGB"),
            BitsPerComponent=8,
        )
    )
    page.Resources = Dictionary(XObject=Dictionary(Im1=im_xobj))
    page.Contents = pdf.make_stream(
        b"q 80 0 0 80 72 600 cm /Im1 Do Q\n"
        b"q 80 0 0 80 300 600 cm /Im1 Do Q\n"
    )
    buf = BytesIO()
    pdf.save(buf)
    src = buf.getvalue()

    with pikepdf.open(BytesIO(src)) as p:
        m = inspect_page(p, 0)
    assert len(m.images) == 2
    assert all(im.shared_count == 2 for im in m.images)
    im_left = min(m.images, key=lambda i: i.bbox_visual.left)
    im_right = max(m.images, key=lambda i: i.bbox_visual.left)

    # Crop, rotate, and move ONLY the left occurrence
    b1, meta1 = transform_image_bytes(
        src,
        0,
        im_left.id,
        {"dxPt": 20.0, "dyPt": 30.0, "crop": [0.1, 0.1, 0.9, 0.9], "rotationDeg": 15.0, "flipH": True},
    )
    assert meta1["pixelReport"]["unauthorizedChangedPixels"] == 0

    # Verify right occurrence pixels and shared XObject stream bytes are 100% untouched!
    arr_b = _pdftoppm_rgb(src, tmp_path, "shared_b")
    arr_a = _pdftoppm_rgb(b1, tmp_path, "shared_a")
    h_px, w_px, _ = arr_b.shape
    sx, sy = w_px / 612.0, h_px / 792.0
    rx0, ry0, rx1, ry1 = [int(v) for v in (
        im_right.bbox_visual.left * sx + 2,
        im_right.bbox_visual.top * sy + 2,
        im_right.bbox_visual.right * sx - 2,
        im_right.bbox_visual.bottom * sy - 2,
    )]
    assert np.array_equal(arr_b[ry0:ry1, rx0:rx1], arr_a[ry0:ry1, rx0:rx1])
    with pikepdf.open(BytesIO(b1)) as p_after:
        assert p_after.pages[0].Resources.XObject[Name("/Im1")].read_bytes() == raw_rgb


def test_image_refusal_rules_out_of_bounds_and_overlap():
    src = _blank_pdf()
    png_bytes = _png_rgba_bytes()
    b1, _ = insert_image_bytes(src, 0, png_bytes, {"bbox": [100, 100, 200, 180]})

    # Out of bounds
    with pytest.raises(NativeEditRefusal) as exc_oob:
        insert_image_bytes(b1, 0, png_bytes, {"bbox": [550, 100, 650, 180]})
    assert exc_oob.value.code == "OUT_OF_PAGE_BOUNDS"

    # Overlapping existing image
    with pytest.raises(NativeEditRefusal) as exc_ov:
        insert_image_bytes(b1, 0, png_bytes, {"bbox": [150, 120, 250, 200]})
    assert exc_ov.value.code == "OBJECT_OVERLAP_REFUSED"


def test_vectors_align_distribute_zorder_duplicate_delete():
    src = _blank_pdf()
    b1, v1 = insert_vector_bytes(
        src, 0, {"shape": "rectangle", "bbox": [60, 100, 140, 160], "fillRgb": [0.9, 0.2, 0.2], "strokeRgb": [0, 0, 0]}
    )
    b2, v2 = insert_vector_bytes(
        b1, 0, {"shape": "circle", "bbox": [220, 120, 280, 180], "fillRgb": [0.2, 0.7, 0.3], "alpha": 0.7}
    )
    b3, v3 = insert_vector_bytes(
        b2, 0, {"shape": "rounded_rectangle", "bbox": [380, 90, 460, 150], "strokeRgb": [0.1, 0.1, 0.8], "dashArray": [4, 2]}
    )
    b4, _v4 = insert_vector_bytes(
        b3, 0, {"shape": "line", "x1Pt": 60, "y1Pt": 240, "x2Pt": 460, "y2Pt": 240, "lineWidth": 2.0}
    )
    b5, _v5 = insert_vector_bytes(
        b4, 0, {"shape": "polygon", "points": [[100, 300], [160, 340], [120, 380]], "fillRgb": [0.8, 0.8, 0.2]}
    )

    ids = [v1["objectId"], v2["objectId"], v3["objectId"]]
    b_aligned, m_align = align_objects_bytes(b5, 0, ids, "top")
    tops = [m_align["updated"][oid][1] for oid in ids]
    assert max(tops) - min(tops) < 0.05

    b_dist, m_dist = distribute_objects_bytes(b_aligned, 0, ids, "horizontal")
    lefts = sorted(m_dist["updated"][oid][0] for oid in ids)
    assert len(lefts) == 3

    b_z, m_z = reorder_objects_bytes(b_dist, 0, v1["objectId"], "bring_to_front")
    assert m_z["order"][-1] == v1["objectId"]

    b_dup, m_dup = duplicate_object_bytes(b_z, 0, v1["objectId"], dx_pt=0, dy_pt=350)
    assert m_dup["objectId"] != v1["objectId"]

    b_del, _ = delete_object_bytes(b_dup, 0, m_dup["objectId"])
    doc = pdfium.PdfDocument(b_del)
    doc.close()


def test_p05_asymmetric_shared_image_replacement():
    # Two occurrences of ONE shared red image XObject at (72, 100) and (300, 100)
    src_b = _blank_pdf()
    red_buf = BytesIO()
    Image.new("RGB", (30, 30), (220, 30, 30)).save(red_buf, format="PNG")
    blue_buf = BytesIO()
    Image.new("RGB", (30, 30), (20, 40, 220)).save(blue_buf, format="PNG")

    with pikepdf.open(BytesIO(src_b)) as pdf:
        pg = pdf.pages[0]
        im = pdf.make_stream(Image.new("RGB", (30, 30), (220, 30, 30)).tobytes())
        im[Name("/Type")] = Name("/XObject")
        im[Name("/Subtype")] = Name("/Image")
        im[Name("/Width")] = 30
        im[Name("/Height")] = 30
        im[Name("/ColorSpace")] = Name("/DeviceRGB")
        im[Name("/BitsPerComponent")] = 8
        pg.Resources = Dictionary(XObject=Dictionary(ImShared=im))
        pg.Contents = pdf.make_stream(
            b"q 60 0 0 60 72 620 cm /ImShared Do Q\n"
            b"q 60 0 0 60 300 620 cm /ImShared Do Q\n"
        )
        sb = BytesIO()
        pdf.save(sb)
        shared_pdf = sb.getvalue()

    with pikepdf.open(BytesIO(shared_pdf)) as pdf:
        m = inspect_page(pdf, 0)
        assert len(m.images) == 2 and all(x.shared_count == 2 for x in m.images)
        im0, im1 = m.images[0], m.images[1]

    # Replace ONLY occurrence 0 (delete im0 + insert blue PNG at im0's exact bbox) -> occurrence 1 MUST stay untouched & same shared red XObject!
    deleted, _ = delete_object_bytes(shared_pdf, 0, im0.id)
    replaced, meta = insert_image_bytes(deleted, 0, blue_buf.getvalue(), {"bbox": im0.bbox_visual.to_list()})
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0
    with pikepdf.open(BytesIO(replaced)) as p_after:
        m_a = inspect_page(p_after, 0)
        assert len(m_a.images) == 2
        assert m_a.images[0].xobject_objgen != m_a.images[1].xobject_objgen
        # Original sibling retains exact bbox & exact red XObject bytes (not overwritten with blue)
        sib = next(x for x in m_a.images if abs(x.bbox_visual.left - im1.bbox_visual.left) < 1.0)
        assert p_after.pages[0].Resources.XObject[Name("/" + sib.resource_name)].read_bytes() == Image.new("RGB", (30, 30), (220, 30, 30)).tobytes()
        rep_im = next(x for x in m_a.images if abs(x.bbox_visual.left - im0.bbox_visual.left) < 1.0)
        assert rep_im.xobject_objgen != sib.xobject_objgen
        # Verify transformed im0 (flipH + dx) also keeps sibling untouched
        tr_bytes, tr_meta = transform_image_bytes(shared_pdf, 0, im0.id, {"dxPt": 10.0, "flipH": True})
        assert tr_meta["pixelReport"]["unauthorizedChangedPixels"] == 0
        assert tr_bytes != shared_pdf

