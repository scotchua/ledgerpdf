"""Regression tests for NE-FIGURE-ID (tagged figure identity binding) and NE-FIGURE-ALT-TYPE (raw altText type validation)."""

from __future__ import annotations

import ast
import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String
from PIL import Image
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor import tagged_editor
from workpaper_engine.native_editor.api import (
    _canonical_preview_id,
    native_edit_apply,
    native_edit_inspect,
    native_edit_inspect_accessibility,
    native_edit_preview,
)
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.tagged_editor import (
    update_tagged_image_alt_bytes,
    validate_tagged_consistency,
)
from workpaper_engine.native_editor.textbox_editor import (
    read_page_edit_objects,
    write_page_edit_objects,
)


def _png_bytes(color: tuple[int, int, int] = (40, 110, 190), size: tuple[int, int] = (40, 30)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _png_b64(color: tuple[int, int, int] = (40, 110, 190), size: tuple[int, int] = (40, 30)) -> str:
    return base64.b64encode(_png_bytes(color=color, size=size)).decode("ascii")


def _make_tagged_single_page_pdf() -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    page.StructParents = 0

    stream = (
        b"/H1 << /MCID 0 >> BDC\n"
        b"BT /F1 14 Tf 1 0 0 1 72 720 Tm (Audit Summary) Tj ET\n"
        b"EMC\n"
        b"/P << /MCID 1 >> BDC\n"
        b"BT /F1 11 Tf 1 0 0 1 72 690 Tm (Cash balances agree cleanly.) Tj ET\n"
        b"EMC\n"
        b"/P << /MCID 2 >> BDC\n"
        b"BT /F1 11 Tf 1 0 0 1 72 580 Tm (Sibling paragraph remains unchanged.) Tj ET\n"
        b"EMC\n"
    )
    page.Contents = pdf.make_stream(stream)

    st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
    doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
    h1_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=page.obj, K=0))
    p1_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=1))
    p2_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=2))
    doc_elem[Name("/K")] = Array([h1_elem, p1_elem, p2_elem])
    st_root[Name("/K")] = Array([doc_elem])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array([0, Array([h1_elem, p1_elem, p2_elem])])))
    st_root[Name("/ParentTreeNextKey")] = 1

    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
    pdf.Root[Name("/StructTreeRoot")] = st_root

    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _make_third_party_two_figures_pdf(*, shared_xobject: bool = False, use_role_map: bool = False) -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))

    im0 = pdf.make_indirect(
        Stream(
            pdf,
            bytes([30, 100, 190] * 16),
            Type=Name("/XObject"),
            Subtype=Name("/Image"),
            Width=4,
            Height=4,
            ColorSpace=Name("/DeviceRGB"),
            BitsPerComponent=8,
        )
    )
    xobjs = Dictionary(Im0=im0)
    if not shared_xobject:
        im1 = pdf.make_indirect(
            Stream(
                pdf,
                bytes([190, 60, 40] * 16),
                Type=Name("/XObject"),
                Subtype=Name("/Image"),
                Width=4,
                Height=4,
                ColorSpace=Name("/DeviceRGB"),
                BitsPerComponent=8,
            )
        )
        xobjs[Name("/Im1")] = im1
    page.Resources = Dictionary(XObject=xobjs)
    page.StructParents = 0

    tag_bytes = b"/Photo" if use_role_map else b"/Figure"
    role_name = Name("/Photo") if use_role_map else Name("/Figure")
    right_xname = b"/Im0" if shared_xobject else b"/Im1"

    stream = (
        tag_bytes + b" << /MCID 0 >> BDC\n"
        b"q 80 0 0 60 72 500 cm /Im0 Do Q\n"
        b"EMC\n"
        + tag_bytes + b" << /MCID 1 >> BDC\n"
        b"q 80 0 0 60 240 500 cm " + right_xname + b" Do Q\n"
        b"EMC\n"
    )
    page.Contents = pdf.make_stream(stream)

    st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
    if use_role_map:
        st_root[Name("/RoleMap")] = Dictionary(Photo=Name("/Figure"))
    doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
    fig0 = pdf.make_indirect(
        Dictionary(
            Type=Name("/StructElem"),
            S=role_name,
            P=doc_elem,
            Pg=page.obj,
            K=0,
            Alt=String("Third party left"),
        )
    )
    fig1 = pdf.make_indirect(
        Dictionary(
            Type=Name("/StructElem"),
            S=role_name,
            P=doc_elem,
            Pg=page.obj,
            K=1,
            Alt=String("Third party right"),
        )
    )
    doc_elem[Name("/K")] = Array([fig0, fig1])
    st_root[Name("/K")] = Array([doc_elem])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array([0, Array([fig0, fig1])])))
    st_root[Name("/ParentTreeNextKey")] = 1

    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
    pdf.Root[Name("/StructTreeRoot")] = st_root

    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _preview_and_apply(
    src_path: Path,
    out_path: Path,
    page_index: int,
    operations: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    src_before = src_path.read_bytes()
    src_sha = sha256(src_before).hexdigest()
    preview = native_edit_preview({
        "path": str(src_path),
        "expectedSha256": src_sha,
        "pageIndex": page_index,
        "operations": operations,
    })
    assert src_path.read_bytes() == src_before
    applied = native_edit_apply({
        "path": str(src_path),
        "output": str(out_path),
        "expectedSha256": src_sha,
        "expectedEditedSha256": preview["editedSha256"],
        "previewId": preview["previewId"],
        "pageIndex": page_index,
        "operations": operations,
        "actor": "user",
    })
    assert src_path.read_bytes() == src_before
    assert out_path.is_file()
    return preview, applied


def _assert_public_refusal(
    src_path: Path,
    out_path: Path,
    page_index: int,
    operations: list[dict[str, Any]],
    *,
    expected_codes: set[str] | None = None,
) -> NativeEditRefusal:
    src_before = src_path.read_bytes()
    src_sha = sha256(src_before).hexdigest()
    with pytest.raises(NativeEditRefusal) as exc_prev:
        native_edit_preview({
            "path": str(src_path),
            "expectedSha256": src_sha,
            "pageIndex": page_index,
            "operations": operations,
        })
    if expected_codes is not None:
        assert exc_prev.value.code in expected_codes
    assert src_path.read_bytes() == src_before
    assert not out_path.exists()

    # Apply with matching previewId must also refuse with zero output and zero source mutation
    preview_id = _canonical_preview_id(src_sha, page_index, operations)
    with pytest.raises(NativeEditRefusal) as exc_apply:
        native_edit_apply({
            "path": str(src_path),
            "output": str(out_path),
            "expectedSha256": src_sha,
            "previewId": preview_id,
            "pageIndex": page_index,
            "operations": operations,
            "actor": "user",
        })
    if expected_codes is not None:
        assert exc_apply.value.code in expected_codes
    assert src_path.read_bytes() == src_before
    assert not out_path.exists()
    return exc_prev.value


def _make_two_native_images_pdf(
    tmp_path: Path,
    *,
    identical_content: bool = False,
    stem: str = "two_imgs",
) -> dict[str, Any]:
    src_path = tmp_path / f"{stem}_base.pdf"
    src_path.write_bytes(_make_tagged_single_page_pdf())
    out_path = tmp_path / f"{stem}_ready.pdf"

    left_b64 = _png_b64((30, 120, 200))
    right_b64 = left_b64 if identical_content else _png_b64((190, 70, 50))
    _prev, applied = _preview_and_apply(
        src_path,
        out_path,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": left_b64,
                "spec": {"xPt": 72, "yPt": 380, "widthPt": 80, "altText": "Left figure alt"},
            },
            {
                "kind": "insert_image",
                "imageBase64": right_b64,
                "spec": {"xPt": 240, "yPt": 380, "widthPt": 80, "altText": "Right figure alt"},
            },
        ],
    )
    left_res, right_res = applied["results"][0], applied["results"][1]
    inspected = native_edit_inspect({"path": str(out_path), "pageIndex": 0, "includePageImage": False})
    imgs = inspected["page"]["images"]
    left_img = next(im for im in imgs if im["mcid"] == left_res["mcid"])
    right_img = next(im for im in imgs if im["mcid"] == right_res["mcid"])
    return {
        "path": out_path,
        "leftId": left_res["objectId"],
        "leftMcid": left_res["mcid"],
        "leftInspectId": left_img["id"],
        "leftXname": left_res["xobjectName"],
        "leftBbox": left_res["bbox"],
        "rightId": right_res["objectId"],
        "rightMcid": right_res["mcid"],
        "rightInspectId": right_img["id"],
        "rightXname": right_res["xobjectName"],
        "rightBbox": right_res["bbox"],
    }


def _rewrite_page_streams(
    src_path: Path,
    dst_path: Path,
    transform_ops: Callable[[pikepdf.Pdf, int, list[tuple[list[Any], Operator]]], list[tuple[list[Any], Operator]]],
    mutate_pdf: Callable[[pikepdf.Pdf], None] | None = None,
) -> None:
    with pikepdf.open(src_path) as pdf:
        page_obj = pdf.pages[0].obj
        c_obj = page_obj.get(Name("/Contents"))
        streams = [c_obj] if isinstance(c_obj, Stream) else list(c_obj)
        for s_idx, stream in enumerate(streams):
            ops = [(list(args), op) for args, op in pikepdf.parse_content_stream(stream)]
            new_ops = transform_ops(pdf, s_idx, ops)
            stream.write(pikepdf.unparse_content_stream(new_ops))
        if mutate_pdf is not None:
            mutate_pdf(pdf)
        pdf.save(dst_path)


def _inspect_image_id_by_mcid(pdf_path: Path, mcid: int) -> str:
    insp = native_edit_inspect({"path": str(pdf_path), "pageIndex": 0, "includePageImage": False})
    return next(im["id"] for im in insp["page"]["images"] if im["mcid"] == mcid)


def _figure_alt_by_mcid(pdf_path: Path) -> dict[int, str | None]:
    acc = native_edit_inspect_accessibility({"path": str(pdf_path)})
    assert acc["validation"]["valid"] is True
    out: dict[int, str | None] = {}
    for node in acc["structure"]["readingOrder"]:
        if node["mappedRole"] == "Figure" and len(node["mcids"]) == 1:
            out[node["mcids"][0]] = node["altText"]
    return out


def _render_page(pdf_path: Path, page_index: int = 0) -> Image.Image:
    with pdfium.PdfDocument(pdf_path) as pdf:
        return pdf[page_index].render().to_pil().convert("RGB")


# ---------------------------------------------------------------------------
# 1. Two-image same-page controls (different AND identical content),
#    both insertion ID and public inspect ID for alt update and delete
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("identical_content", [False, True])
def test_two_native_images_same_page_alt_and_delete_both_id_flows(tmp_path: Path, identical_content: bool):
    fx = _make_two_native_images_pdf(
        tmp_path,
        identical_content=identical_content,
        stem="ident" if identical_content else "diff",
    )

    # 1A. Update LEFT alt via insertion ID -> only left changes
    step_alt_left = tmp_path / "alt_left.pdf"
    _preview_and_apply(
        fx["path"],
        step_alt_left,
        0,
        [
            {
                "kind": "transform_image",
                "objectId": fx["leftId"],
                "patch": {"altText": "Left updated via insertion ID"},
            }
        ],
    )
    alts_1 = _figure_alt_by_mcid(step_alt_left)
    assert alts_1 == {
        fx["leftMcid"]: "Left updated via insertion ID",
        fx["rightMcid"]: "Right figure alt",
    }
    with pikepdf.open(step_alt_left) as pdf1:
        eo1 = read_page_edit_objects(pdf1.pages[0].obj)
        assert eo1[fx["leftId"]]["altText"] == "Left updated via insertion ID"
        assert eo1[fx["rightId"]]["altText"] == "Right figure alt"

    # 1B. Update RIGHT alt via public inspect ID -> only right changes
    insp1 = native_edit_inspect({"path": str(step_alt_left), "pageIndex": 0, "includePageImage": False})
    right_inspect_1 = next(im["id"] for im in insp1["page"]["images"] if im["mcid"] == fx["rightMcid"])
    step_alt_right = tmp_path / "alt_right.pdf"
    _preview_and_apply(
        step_alt_left,
        step_alt_right,
        0,
        [
            {
                "kind": "transform_image",
                "objectId": right_inspect_1,
                "patch": {"altText": "Right updated via inspect ID"},
            }
        ],
    )
    alts_2 = _figure_alt_by_mcid(step_alt_right)
    assert alts_2 == {
        fx["leftMcid"]: "Left updated via insertion ID",
        fx["rightMcid"]: "Right updated via inspect ID",
    }
    with pikepdf.open(step_alt_right) as pdf2:
        eo2 = read_page_edit_objects(pdf2.pages[0].obj)
        assert eo2[fx["leftId"]]["altText"] == "Left updated via insertion ID"
        assert eo2[fx["rightId"]]["altText"] == "Right updated via inspect ID"

    # 1C. Delete LEFT via public inspect ID -> left removed, right completely preserved
    insp2 = native_edit_inspect({"path": str(step_alt_right), "pageIndex": 0, "includePageImage": False})
    left_inspect_2 = next(im["id"] for im in insp2["page"]["images"] if im["mcid"] == fx["leftMcid"])
    step_del_left = tmp_path / "del_left.pdf"
    _p_del_l, a_del_l = _preview_and_apply(
        step_alt_right,
        step_del_left,
        0,
        [{"kind": "delete_object", "objectId": left_inspect_2}],
    )
    assert a_del_l["results"][0]["deletedObjectId"] == fx["leftId"]
    assert a_del_l["results"][0]["deletedMcid"] == fx["leftMcid"]

    insp_after_del_l = native_edit_inspect({"path": str(step_del_left), "pageIndex": 0, "includePageImage": False})
    assert [im["mcid"] for im in insp_after_del_l["page"]["images"]] == [fx["rightMcid"]]
    assert _figure_alt_by_mcid(step_del_left) == {fx["rightMcid"]: "Right updated via inspect ID"}
    with pikepdf.open(step_del_left) as pdf3:
        eo3 = read_page_edit_objects(pdf3.pages[0].obj)
        assert set(eo3.keys()) == {fx["rightId"]}
        assert eo3[fx["rightId"]]["altText"] == "Right updated via inspect ID"

    # 1D. Delete RIGHT via stable insertion ID -> right cleanly removed
    step_del_right = tmp_path / "del_right.pdf"
    _p_del_r, a_del_r = _preview_and_apply(
        step_del_left,
        step_del_right,
        0,
        [{"kind": "delete_object", "objectId": fx["rightId"]}],
    )
    assert a_del_r["results"][0]["deletedObjectId"] == fx["rightId"]
    assert a_del_r["results"][0]["deletedMcid"] == fx["rightMcid"]

    insp_final = native_edit_inspect({"path": str(step_del_right), "pageIndex": 0, "includePageImage": False})
    assert insp_final["page"]["images"] == []
    assert _figure_alt_by_mcid(step_del_right) == {}
    with pikepdf.open(step_del_right) as pdf4:
        assert read_page_edit_objects(pdf4.pages[0].obj) == {}


# ---------------------------------------------------------------------------
# 2. NE-FIGURE-ID Scenario A: dropped left marker + stale left MCID -> right
# ---------------------------------------------------------------------------


def test_dropped_left_marker_with_stale_left_mcid_pointing_to_right_refuses(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem="scen_a")
    tampered = tmp_path / "scen_a_tampered.pdf"

    def _drop_left_marker(_pdf: pikepdf.Pdf, _s_idx: int, ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
        out = []
        for args, op in ops:
            if str(op) == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                props = Dictionary(args[1])
                if props.get(Name("/MCID")) == fx["leftMcid"] and Name("/LedgerPDFId") in props:
                    del props[Name("/LedgerPDFId")]
                    out.append(([args[0], props], op))
                    continue
            out.append((args, op))
        return out

    def _stale_left_mcid(pdf: pikepdf.Pdf) -> None:
        eo = read_page_edit_objects(pdf.pages[0].obj)
        eo[fx["leftId"]]["mcid"] = fx["rightMcid"]  # stale left metadata references right MCID
        write_page_edit_objects(pdf, pdf.pages[0].obj, eo)

    _rewrite_page_streams(fx["path"], tampered, _drop_left_marker, mutate_pdf=_stale_left_mcid)

    # Confirm baseline structure is still structurally valid (defect triggers inside identity resolution)
    assert validate_tagged_consistency(tampered.read_bytes())["valid"] is True

    insp = native_edit_inspect({"path": str(tampered), "pageIndex": 0, "includePageImage": False})
    left_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["leftMcid"])
    right_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["rightMcid"])

    # Every ambiguous / conflicting target must refuse with zero output and zero source mutation
    for oid in (fx["leftId"], left_insp, fx["rightId"], right_insp):
        _assert_public_refusal(
            tampered,
            tmp_path / f"out_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Should never write"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )
        _assert_public_refusal(
            tampered,
            tmp_path / f"out_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT", "TAGGED_OP_UNSUPPORTED"},
        )

    # Right Figure and metadata remain completely untouched
    assert _figure_alt_by_mcid(tampered) == {
        fx["leftMcid"]: "Left figure alt",
        fx["rightMcid"]: "Right figure alt",
    }
    with pikepdf.open(tampered) as pdf_chk:
        eo_chk = read_page_edit_objects(pdf_chk.pages[0].obj)
        assert eo_chk[fx["rightId"]]["altText"] == "Right figure alt"


# ---------------------------------------------------------------------------
# 3. NE-FIGURE-ID Scenario B: both markers removed + aliased left MCID & bbox
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("alias_xname", [False, True])
def test_removed_both_markers_and_aliased_left_mcid_bbox_refuses_delete_and_alt(tmp_path: Path, alias_xname: bool):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem=f"scen_b_{alias_xname}")
    tampered = tmp_path / f"scen_b_tampered_{alias_xname}.pdf"

    def _drop_all_markers(_pdf: pikepdf.Pdf, _s_idx: int, ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
        out = []
        for args, op in ops:
            if str(op) == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                props = Dictionary(args[1])
                if Name("/LedgerPDFId") in props:
                    del props[Name("/LedgerPDFId")]
                    out.append(([args[0], props], op))
                    continue
            out.append((args, op))
        return out

    def _alias_left_to_right(pdf: pikepdf.Pdf) -> None:
        eo = read_page_edit_objects(pdf.pages[0].obj)
        eo[fx["leftId"]]["mcid"] = fx["rightMcid"]
        eo[fx["leftId"]]["bbox"] = list(fx["rightBbox"])
        if alias_xname:
            eo[fx["leftId"]]["xobjectName"] = fx["rightXname"]
        write_page_edit_objects(pdf, pdf.pages[0].obj, eo)

    _rewrite_page_streams(fx["path"], tampered, _drop_all_markers, mutate_pdf=_alias_left_to_right)

    assert validate_tagged_consistency(tampered.read_bytes())["valid"] is True

    insp = native_edit_inspect({"path": str(tampered), "pageIndex": 0, "includePageImage": False})
    left_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["leftMcid"])
    right_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["rightMcid"])

    # Deleting left (or right) by insertion ID or inspect ID MUST refuse and NEVER delete RIGHT
    for oid in (fx["leftId"], left_insp, fx["rightId"], right_insp):
        _assert_public_refusal(
            tampered,
            tmp_path / f"out_del_{alias_xname}_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT", "TAGGED_OP_UNSUPPORTED"},
        )
        _assert_public_refusal(
            tampered,
            tmp_path / f"out_alt_{alias_xname}_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )

    # Both images remain present on the page
    insp_after = native_edit_inspect({"path": str(tampered), "pageIndex": 0, "includePageImage": False})
    assert {im["mcid"] for im in insp_after["page"]["images"]} == {fx["leftMcid"], fx["rightMcid"]}


# ---------------------------------------------------------------------------
# 4. Shared-marker negative tests (duplicate /LedgerPDFId across two images)
# ---------------------------------------------------------------------------


def test_shared_ledger_marker_across_two_images_refuses_alt_and_delete(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=True, stem="shared_marker")
    tampered = tmp_path / "shared_marker_tampered.pdf"

    def _duplicate_left_marker(_pdf: pikepdf.Pdf, _s_idx: int, ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
        out = []
        for args, op in ops:
            if str(op) == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                props = Dictionary(args[1])
                if props.get(Name("/MCID")) == fx["rightMcid"]:
                    props[Name("/LedgerPDFId")] = String(fx["leftId"])
                    out.append(([args[0], props], op))
                    continue
            out.append((args, op))
        return out

    _rewrite_page_streams(fx["path"], tampered, _duplicate_left_marker)
    assert validate_tagged_consistency(tampered.read_bytes())["valid"] is True

    insp = native_edit_inspect({"path": str(tampered), "pageIndex": 0, "includePageImage": False})
    left_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["leftMcid"])
    right_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["rightMcid"])

    for oid in (fx["leftId"], fx["rightId"], left_insp, right_insp):
        _assert_public_refusal(
            tampered,
            tmp_path / f"shared_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked shared marker"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )
        _assert_public_refusal(
            tampered,
            tmp_path / f"shared_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )


# ---------------------------------------------------------------------------
# 5. Stale coordinates (metadata bbox AND StructElem /Layout /BBox)
# ---------------------------------------------------------------------------


def test_stale_metadata_bbox_and_stale_layout_bbox_refuse_alt_and_delete(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem="stale_coords")

    # 5A. Stale /WPT_EditObjects bbox (shifted +30pt horizontally)
    stale_meta_path = tmp_path / "stale_meta_bbox.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        eo = read_page_edit_objects(pdf.pages[0].obj)
        l, t, r, b = eo[fx["leftId"]]["bbox"]
        eo[fx["leftId"]]["bbox"] = [l + 30.0, t, r + 30.0, b]
        write_page_edit_objects(pdf, pdf.pages[0].obj, eo)
        pdf.save(stale_meta_path)

    stale_meta_left_insp = _inspect_image_id_by_mcid(stale_meta_path, fx["leftMcid"])
    for oid in (fx["leftId"], stale_meta_left_insp):
        _assert_public_refusal(
            stale_meta_path,
            tmp_path / f"stale_meta_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked stale meta"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )
        _assert_public_refusal(
            stale_meta_path,
            tmp_path / f"stale_meta_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )

    # 5B. Stale StructElem /A /Layout /BBox (swapped left's Layout BBox to right's user BBox)
    stale_layout_path = tmp_path / "stale_layout_bbox.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        doc_elem = pdf.Root[Name("/StructTreeRoot")][Name("/K")][0]
        left_fig = next(k for k in doc_elem[Name("/K")] if k.get(Name("/K")) == fx["leftMcid"])
        right_fig = next(k for k in doc_elem[Name("/K")] if k.get(Name("/K")) == fx["rightMcid"])
        left_fig[Name("/A")] = Dictionary(O=Name("/Layout"), BBox=Array(list(right_fig[Name("/A")][Name("/BBox")])))
        pdf.save(stale_layout_path)

    stale_layout_left_insp = _inspect_image_id_by_mcid(stale_layout_path, fx["leftMcid"])
    for oid in (fx["leftId"], stale_layout_left_insp):
        _assert_public_refusal(
            stale_layout_path,
            tmp_path / f"stale_layout_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked stale layout"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )
        _assert_public_refusal(
            stale_layout_path,
            tmp_path / f"stale_layout_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )


# ---------------------------------------------------------------------------
# 6. Extra marks or painted content under MCID must refuse delete
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra_label,extra_ops_bytes",
    [
        ("nested_artifact", b"/Artifact BMC\nEMC\n"),
        ("painted_vector", b"q 0.9 0.1 0.1 rg 72 370 20 5 re f Q\n"),
        ("painted_text", b"BT /F1 8 Tf 1 0 0 1 72 375 Tm (Inline caption) Tj ET\n"),
    ],
)
def test_delete_refuses_when_other_marks_or_content_share_image_mcid(
    tmp_path: Path,
    extra_label: str,
    extra_ops_bytes: bytes,
):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem=f"extra_{extra_label}")
    tampered = tmp_path / f"extra_{extra_label}_tampered.pdf"

    def _inject_inside_left_mcid(pdf: pikepdf.Pdf, _s_idx: int, ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
        extra_stream = pdf.make_stream(extra_ops_bytes)
        extra_ops = [(list(args), op) for args, op in pikepdf.parse_content_stream(extra_stream)]
        out: list[tuple[list[Any], Operator]] = []
        in_left = False
        depth = 0
        for args, op in ops:
            oname = str(op)
            if not in_left and oname == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                if args[1].get(Name("/MCID")) == fx["leftMcid"]:
                    in_left = True
                    depth = 1
                    out.append((args, op))
                    continue
            if in_left:
                if oname in ("BDC", "BMC"):
                    depth += 1
                elif oname == "EMC":
                    depth -= 1
                    if depth == 0:
                        out.extend(extra_ops)
                        in_left = False
            out.append((args, op))
        return out

    _rewrite_page_streams(fx["path"], tampered, _inject_inside_left_mcid)
    assert validate_tagged_consistency(tampered.read_bytes())["valid"] is True

    insp = native_edit_inspect({"path": str(tampered), "pageIndex": 0, "includePageImage": False})
    left_insp = next(im["id"] for im in insp["page"]["images"] if im["mcid"] == fx["leftMcid"])

    for oid in (fx["leftId"], left_insp):
        _assert_public_refusal(
            tampered,
            tmp_path / f"out_extra_{extra_label}_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_SHARED_MCID_UNSUPPORTED"},
        )


# ---------------------------------------------------------------------------
# 7. Wrong structure owner role, duplicate StructElem owner, resource mismatch,
#    and malformed metadata values
# ---------------------------------------------------------------------------


def test_wrong_owner_role_duplicate_struct_owner_resource_and_malformed_metadata_refuse(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem="struct_bad")

    # 7A. Wrong structure owner role (/P instead of /Figure)
    wrong_role_path = tmp_path / "wrong_role.pdf"

    def _retag_left_to_p(_pdf: pikepdf.Pdf, _s_idx: int, ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
        out = []
        for args, op in ops:
            if str(op) == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                if args[1].get(Name("/MCID")) == fx["leftMcid"]:
                    out.append(([Name("/P"), args[1]], op))
                    continue
            out.append((args, op))
        return out

    def _retag_struct_to_p(pdf: pikepdf.Pdf) -> None:
        doc_elem = pdf.Root[Name("/StructTreeRoot")][Name("/K")][0]
        left_elem = next(k for k in doc_elem[Name("/K")] if k.get(Name("/K")) == fx["leftMcid"])
        left_elem[Name("/S")] = Name("/P")

    _rewrite_page_streams(fx["path"], wrong_role_path, _retag_left_to_p, mutate_pdf=_retag_struct_to_p)
    wrong_role_left_insp = _inspect_image_id_by_mcid(wrong_role_path, fx["leftMcid"])

    for oid in (fx["leftId"], wrong_role_left_insp):
        _assert_public_refusal(
            wrong_role_path,
            tmp_path / f"wrong_role_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Not a figure"}}],
            expected_codes={"TAGGED_STRUCTURE_UNSAFE"},
        )
        _assert_public_refusal(
            wrong_role_path,
            tmp_path / f"wrong_role_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_STRUCTURE_UNSAFE"},
        )

    # 7B. Duplicate StructElem ownership of the same MCID in /StructTreeRoot
    dup_owner_path = tmp_path / "dup_owner.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        doc_elem = pdf.Root[Name("/StructTreeRoot")][Name("/K")][0]
        extra_fig = pdf.make_indirect(
            Dictionary(
                Type=Name("/StructElem"),
                S=Name("/Figure"),
                P=doc_elem,
                Pg=pdf.pages[0].obj,
                K=fx["leftMcid"],
                Alt=String("Duplicate figure owner"),
            )
        )
        doc_elem[Name("/K")] = Array([*list(doc_elem[Name("/K")]), extra_fig])
        pdf.save(dup_owner_path)

    assert validate_tagged_consistency(dup_owner_path.read_bytes())["valid"] is False
    _assert_public_refusal(
        dup_owner_path,
        tmp_path / "dup_owner_out.pdf",
        0,
        [{"kind": "transform_image", "objectId": fx["leftId"], "patch": {"altText": "Blocked dup owner"}}],
        expected_codes={"TAGGED_STRUCTURE_UNSAFE"},
    )

    # 7C. Metadata resource mismatch (left metadata claims right's xobjectName)
    res_mismatch_path = tmp_path / "res_mismatch.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        eo = read_page_edit_objects(pdf.pages[0].obj)
        eo[fx["leftId"]]["xobjectName"] = fx["rightXname"]
        write_page_edit_objects(pdf, pdf.pages[0].obj, eo)
        pdf.save(res_mismatch_path)

    res_mismatch_left_insp = _inspect_image_id_by_mcid(res_mismatch_path, fx["leftMcid"])
    for oid in (fx["leftId"], res_mismatch_left_insp):
        _assert_public_refusal(
            res_mismatch_path,
            tmp_path / f"res_mismatch_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked resource mismatch"}}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )
        _assert_public_refusal(
            res_mismatch_path,
            tmp_path / f"res_mismatch_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"},
        )

    # 7D. Malformed metadata values (bool mcid, string mcid, bad bbox, mismatched id, digest mismatch)
    malformed_cases: list[tuple[str, dict[str, Any]]] = [
        ("bool_mcid", {"mcid": True}),
        ("str_mcid", {"mcid": str(fx["leftMcid"])}),
        ("bad_bbox", {"bbox": [72, 380, "bad", 440]}),
        ("wrong_id_field", {"id": "im_other_key"}),
        ("bool_rot", {"rotationDeg": True}),
    ]
    for label, patch_meta in malformed_cases:
        bad_meta_path = tmp_path / f"malformed_{label}.pdf"
        with pikepdf.open(fx["path"]) as pdf:
            eo = read_page_edit_objects(pdf.pages[0].obj)
            eo[fx["leftId"]].update(patch_meta)
            write_page_edit_objects(pdf, pdf.pages[0].obj, eo)
            pdf.save(bad_meta_path)

        bad_meta_left_insp = _inspect_image_id_by_mcid(bad_meta_path, fx["leftMcid"])
        for oid in (fx["leftId"], bad_meta_left_insp):
            _assert_public_refusal(
                bad_meta_path,
                tmp_path / f"malformed_alt_{label}_{oid}.pdf",
                0,
                [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked malformed"}}],
                expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT", "TAGGED_STRUCTURE_UNSAFE"},
            )
            _assert_public_refusal(
                bad_meta_path,
                tmp_path / f"malformed_del_{label}_{oid}.pdf",
                0,
                [{"kind": "delete_object", "objectId": oid}],
                expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT", "TAGGED_STRUCTURE_UNSAFE"},
            )

    bad_digest_path = tmp_path / "malformed_digest.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        pdf.pages[0].obj[Name("/WPT_EditObjectsDigest")] = String("0" * 64)
        pdf.save(bad_digest_path)
    bad_digest_left_insp = _inspect_image_id_by_mcid(bad_digest_path, fx["leftMcid"])
    for oid in (fx["leftId"], bad_digest_left_insp):
        _assert_public_refusal(
            bad_digest_path,
            tmp_path / f"malformed_digest_alt_{oid}.pdf",
            0,
            [{"kind": "transform_image", "objectId": oid, "patch": {"altText": "Blocked bad digest"}}],
            expected_codes={"TAGGED_STRUCTURE_UNSAFE"},
        )
        _assert_public_refusal(
            bad_digest_path,
            tmp_path / f"malformed_digest_del_{oid}.pdf",
            0,
            [{"kind": "delete_object", "objectId": oid}],
            expected_codes={"TAGGED_STRUCTURE_UNSAFE"},
        )


# ---------------------------------------------------------------------------
# 8. Ordinary third-party Figure alt updates preserved; third-party delete refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "shared_xobject,use_role_map",
    [
        (False, False),
        (True, False),
        (False, True),
    ],
)
def test_third_party_figure_alt_update_preserved_and_delete_refused(
    tmp_path: Path,
    shared_xobject: bool,
    use_role_map: bool,
):
    src_path = tmp_path / f"tp_s{shared_xobject}_r{use_role_map}.pdf"
    src_path.write_bytes(_make_third_party_two_figures_pdf(shared_xobject=shared_xobject, use_role_map=use_role_map))
    assert validate_tagged_consistency(src_path.read_bytes())["valid"] is True

    insp = native_edit_inspect({"path": str(src_path), "pageIndex": 0, "includePageImage": False})
    imgs = insp["page"]["images"]
    assert len(imgs) == 2
    left_img = next(im for im in imgs if im["mcid"] == 0)
    right_img = next(im for im in imgs if im["mcid"] == 1)

    # Public Preview -> Apply -> Reopen alt edit on left third-party Figure succeeds cleanly
    out_alt = tmp_path / f"tp_alt_s{shared_xobject}_r{use_role_map}.pdf"
    _preview_and_apply(
        src_path,
        out_alt,
        0,
        [
            {
                "kind": "transform_image",
                "objectId": left_img["id"],
                "patch": {"altText": "Updated third-party figure"},
            }
        ],
    )
    assert _figure_alt_by_mcid(out_alt) == {
        0: "Updated third-party figure",
        1: "Third party right",
    }
    with pikepdf.open(out_alt) as pdf_after:
        assert read_page_edit_objects(pdf_after.pages[0].obj) == {}

    # Deleting a third-party Figure must refuse cleanly without mutating source or creating output
    right_img_after_id = _inspect_image_id_by_mcid(out_alt, 1)
    _assert_public_refusal(
        out_alt,
        tmp_path / f"tp_del_s{shared_xobject}_r{use_role_map}.pdf",
        0,
        [{"kind": "delete_object", "objectId": right_img_after_id}],
        expected_codes={"TAGGED_OP_UNSUPPORTED"},
    )


# ---------------------------------------------------------------------------
# 9. Tagged figure deletion must preserve other objects and their paint state
# ---------------------------------------------------------------------------


def test_delete_refuses_image_inspect_id_that_also_identifies_a_textbox(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path)
    with_textbox = tmp_path / "with_textbox.pdf"
    _, applied = _preview_and_apply(fx["path"], with_textbox, 0, [{
        "kind": "insert_textbox",
        "role": "P",
        "spec": {"text": "Keep this note", "bbox": [72, 510, 300, 555], "fontSizePt": 12},
    }])
    textbox_id = applied["results"][0]["objectId"]
    collision_id = _inspect_image_id_by_mcid(with_textbox, fx["leftMcid"])
    collision = tmp_path / "collision.pdf"

    with pikepdf.open(with_textbox) as pdf:
        page = pdf.pages[0].obj
        objects = read_page_edit_objects(page)
        entry = objects.pop(textbox_id)
        entry["id"] = collision_id
        objects[collision_id] = entry
        write_page_edit_objects(pdf, page, objects)
        for stream in page.Contents:
            original = stream.read_bytes()
            updated = original.replace(textbox_id.encode(), collision_id.encode())
            if updated != original:
                stream.write(updated)
        pdf.save(collision)

    inspected = native_edit_inspect({"path": str(collision), "pageIndex": 0, "includePageImage": False})["page"]
    assert len(inspected["images"]) == 2
    assert any(im["id"] == collision_id and im["mcid"] == fx["leftMcid"] for im in inspected["images"])
    assert any(tb["id"] == collision_id and tb["text"] == "Keep this note" for tb in inspected["textBoxes"])
    _assert_public_refusal(collision, tmp_path / "must_not_delete.pdf", 0, [
        {"kind": "delete_object", "objectId": collision_id},
    ], expected_codes={"TAGGED_FIGURE_IDENTITY_CONFLICT"})


def test_delete_replaces_page_stream_without_rewriting_form_alias(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path)
    aliased = tmp_path / "aliased.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        first = pdf.pages[0].obj
        original_contents = pdf.make_indirect(Array(list(first.Contents)))
        first.Contents = original_contents
        placement = next(s for s in original_contents if fx["leftId"].encode() in s.read_bytes())
        original_placement = placement.read_bytes() + b"\nq 1 0 1 rg 153 379 3 5 re f Q\n"
        placement.write(original_placement)
        placement.Type = Name.XObject
        placement.Subtype = Name.Form
        placement.BBox = Array([0, 0, 612, 792])
        placement.Resources = first.Resources
        second = pdf.add_blank_page(page_size=(612, 792)).obj
        second.Resources = Dictionary(XObject=Dictionary(Alias=placement))
        second.Contents = pdf.make_stream(b"/Artifact BMC q /Alias Do Q EMC")
        second.WPT_TestContentsAlias = original_contents
        pdf.save(aliased)

    original_second = _render_page(aliased, 1)
    assert original_second.getpixel((110, 410)) == (30, 120, 200)
    out = tmp_path / "alias_preserved.pdf"
    _, applied = _preview_and_apply(aliased, out, 0, [{"kind": "delete_object", "objectId": fx["leftId"]}])
    assert applied["results"][0]["deletedObjectId"] == fx["leftId"]
    first_after = _render_page(out)
    assert first_after.getpixel((110, 410)) == (255, 255, 255)
    assert first_after.getpixel((270, 410)) == (190, 70, 50)
    assert first_after.getpixel((154, 410)) == (255, 0, 255)
    assert _render_page(out, 1).tobytes() == original_second.tobytes()
    with pikepdf.open(out) as pdf:
        second = pdf.pages[1].obj
        placement = second.Resources.XObject.Alias
        assert placement.read_bytes() == original_placement
        assert any(s.objgen == placement.objgen for s in second.WPT_TestContentsAlias)
        assert all(s.objgen != placement.objgen for s in pdf.pages[0].Contents)


def test_delete_still_refuses_a_placement_stream_shared_by_two_pages(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path)
    shared = tmp_path / "shared_between_pages.pdf"
    mcid = fx["leftMcid"]
    with pikepdf.open(fx["path"]) as pdf:
        first = pdf.pages[0].obj
        second = pdf.add_blank_page(page_size=(612, 792)).obj
        second.Resources = first.Resources
        second.Contents = next(s for s in first.Contents if fx["leftId"].encode() in s.read_bytes())
        second.StructParents = 1
        root = pdf.Root.StructTreeRoot
        doc = root.K[0]
        figure = pdf.make_indirect(Dictionary(
            Type=Name.StructElem, S=Name.Figure, P=doc, Pg=second, K=mcid, Alt=String("Second page figure"),
        ))
        doc.K.append(figure)
        root.ParentTree.Nums.append(1)
        root.ParentTree.Nums.append(Array([None] * mcid + [figure]))
        root.ParentTreeNextKey = 2
        pdf.save(shared)

    assert validate_tagged_consistency(shared.read_bytes())["valid"] is True
    assert _render_page(shared, 1).getpixel((110, 410)) == (30, 120, 200)
    _assert_public_refusal(shared, tmp_path / "must_not_delete_shared.pdf", 0, [
        {"kind": "delete_object", "objectId": fx["leftId"]},
    ], expected_codes={"SHARED_CONTENT_STREAM_UNSUPPORTED"})


def test_delete_refuses_color_leak_into_independent_mark_inside_pixel_padding(tmp_path: Path):
    fx = _make_two_native_images_pdf(tmp_path)
    unsafe = tmp_path / "unsafe_color.pdf"
    with pikepdf.open(fx["path"]) as pdf:
        placement = next(s for s in pdf.pages[0].Contents if fx["leftId"].encode() in s.read_bytes())
        original = placement.read_bytes()
        assert b"BDC\nq" in original
        placement.write(original.replace(b"BDC\nq", b"BDC\n1 0 1 rg\nq") + b"\nq 153 379 3 5 re f Q\n")
        pdf.save(unsafe)

    mark = (154, 410)
    assert _render_page(unsafe).getpixel(mark) == (255, 0, 255)
    inspected_id = _inspect_image_id_by_mcid(unsafe, fx["leftMcid"])
    for selected_id in (fx["leftId"], inspected_id):
        _assert_public_refusal(unsafe, tmp_path / f"unsafe_color_{selected_id}.pdf", 0, [
            {"kind": "delete_object", "objectId": selected_id},
        ], expected_codes={"TAGGED_SHARED_MCID_UNSUPPORTED"})
    assert _render_page(unsafe).getpixel(mark) == (255, 0, 255)


@pytest.mark.parametrize("pending_path", [False, True])
def test_delete_native_crop_requires_an_empty_incoming_path_across_streams(tmp_path: Path, pending_path: bool):
    src = tmp_path / "crop_base.pdf"
    src.write_bytes(_make_tagged_single_page_pdf())
    cropped = tmp_path / "crop_ready.pdf"
    _, inserted = _preview_and_apply(src, cropped, 0, [{
        "kind": "insert_image",
        "imageBase64": _png_b64(),
        "spec": {
            "bbox": [72, 380, 152, 440], "altText": "Cropped figure",
            "crop": [0.1, 0.1, 0.9, 0.9], "alpha": 0.6, "rotationDeg": 15,
        },
    }])
    image_id = inserted["results"][0]["objectId"]
    with_path = tmp_path / "crop_with_path.pdf"
    with pikepdf.open(cropped) as pdf:
        page = pdf.pages[0].obj
        contents = list(page.Contents)
        path_bytes = b"72 320 5 5 re" if pending_path else b"72 320 5 5 re n"
        page.Contents = Array([*contents[:-1], pdf.make_stream(path_bytes), contents[-1]])
        pdf.save(with_path)

    out = tmp_path / "crop_deleted.pdf"
    op = [{"kind": "delete_object", "objectId": image_id}]
    if pending_path:
        _assert_public_refusal(with_path, out, 0, op, expected_codes={"TAGGED_SHARED_MCID_UNSUPPORTED"})
    else:
        assert _render_page(with_path).getpixel((110, 410)) != (255, 255, 255)
        _, applied = _preview_and_apply(with_path, out, 0, op)
        assert applied["results"][0]["deletedObjectId"] == image_id
        assert _render_page(out).tobytes() == _render_page(src).tobytes()


# ---------------------------------------------------------------------------
# 10. NE-FIGURE-ALT-TYPE: no frame introspection, raw type validation, never "None"
# ---------------------------------------------------------------------------


def test_no_frame_introspection_and_raw_alt_text_type_validation(tmp_path: Path):
    tagged_src = Path(tagged_editor.__file__).read_text(encoding="utf-8")
    frame_symbols = {"currentframe", "_getframe", "getouterframes", "f_locals", "f_back"}
    for node in ast.walk(ast.parse(tagged_src)):
        if isinstance(node, ast.Attribute):
            assert node.attr not in frame_symbols
        if isinstance(node, ast.Name):
            assert node.id not in frame_symbols
        if isinstance(node, ast.ImportFrom):
            assert not any(alias.name in frame_symbols for alias in node.names)

    fx = _make_two_native_images_pdf(tmp_path, identical_content=False, stem="alt_type")
    src_bytes = fx["path"].read_bytes()

    bad_values: list[Any] = [None, "", "   ", "\t\n", 123, 0, 3.14, True, False, ["alt"], {"text": "alt"}]

    for idx, bad_alt in enumerate(bad_values):
        # Public Preview & Apply with insertion ID and inspect ID must refuse before conversion
        for oid in (fx["leftId"], fx["leftInspectId"]):
            _assert_public_refusal(
                fx["path"],
                tmp_path / f"bad_alt_{idx}_{oid}.pdf",
                0,
                [{"kind": "transform_image", "objectId": oid, "patch": {"altText": bad_alt}}],
                expected_codes={"ALT_TEXT_REQUIRED"},
            )
        # Direct helper call must also refuse with ALT_TEXT_REQUIRED
        with pytest.raises(NativeEditRefusal) as exc_direct:
            update_tagged_image_alt_bytes(src_bytes, 0, fx["leftId"], bad_alt)
        assert exc_direct.value.code == "ALT_TEXT_REQUIRED"

    # Confirm original alt text was never rewritten to "None" or any stringified non-string
    assert _figure_alt_by_mcid(fx["path"]) == {
        fx["leftMcid"]: "Left figure alt",
        fx["rightMcid"]: "Right figure alt",
    }

    # Third-party Figure also refuses null/non-string altText cleanly via public API
    tp_path = tmp_path / "tp_alt_type.pdf"
    tp_path.write_bytes(_make_third_party_two_figures_pdf())
    tp_insp = native_edit_inspect({"path": str(tp_path), "pageIndex": 0, "includePageImage": False})
    tp_left_id = next(im["id"] for im in tp_insp["page"]["images"] if im["mcid"] == 0)
    for idx, bad_alt in enumerate((None, "", "  ", 42, False, ["x"])):
        _assert_public_refusal(
            tp_path,
            tmp_path / f"tp_bad_alt_{idx}.pdf",
            0,
            [{"kind": "transform_image", "objectId": tp_left_id, "patch": {"altText": bad_alt}}],
            expected_codes={"ALT_TEXT_REQUIRED"},
        )
    assert _figure_alt_by_mcid(tp_path) == {0: "Third party left", 1: "Third party right"}
