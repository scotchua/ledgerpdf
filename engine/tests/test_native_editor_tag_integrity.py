"""Regression tests for tagged PDF integrity: shared/inline MCID, reading order, historic roles, partial coordinates & Layout BBox, figure alt metadata, and shared/inherited resources."""

from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
from PIL import Image
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor.api import (
    _canonical_preview_id,
    native_edit_apply,
    native_edit_inspect,
    native_edit_inspect_accessibility,
    native_edit_preview,
)
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.object_editor import insert_image_bytes, transform_image_bytes
from workpaper_engine.native_editor.tagged_editor import (
    insert_tagged_textbox_bytes,
    inspect_structure_tree,
    validate_tagged_consistency,
)
from workpaper_engine.native_editor.textbox_editor import (
    read_page_edit_objects,
    resolve_inherited_resources,
    write_page_edit_objects,
)


def _png_bytes(color: tuple[int, int, int] = (40, 110, 190), size: tuple[int, int] = (40, 30)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _png_b64(color: tuple[int, int, int] = (40, 110, 190), size: tuple[int, int] = (40, 30)) -> str:
    return base64.b64encode(_png_bytes(color=color, size=size)).decode("ascii")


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


def _make_tagged_single_page_pdf(p1_extra_inside_mcid: bytes = b"") -> bytes:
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
        + p1_extra_inside_mcid
        + b"EMC\n"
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


def _make_blank_first_page_tagged_pdf() -> bytes:
    pdf = pikepdf.Pdf.new()
    _page0 = pdf.add_blank_page(page_size=(612, 792))
    page1 = pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    page1.Resources = Dictionary(Font=Dictionary(F1=font))
    page1.StructParents = 0
    page1.Contents = pdf.make_stream(
        b"/H1 << /MCID 0 >> BDC\n"
        b"BT /F1 14 Tf 1 0 0 1 72 720 Tm (Page Two Heading) Tj ET\n"
        b"EMC\n"
        b"/P << /MCID 1 >> BDC\n"
        b"BT /F1 11 Tf 1 0 0 1 72 680 Tm (Page two body paragraph.) Tj ET\n"
        b"EMC\n"
    )

    st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
    doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
    h1_p1 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=page1.obj, K=0))
    p_p1 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page1.obj, K=1))
    doc_elem[Name("/K")] = Array([h1_p1, p_p1])
    st_root[Name("/K")] = Array([doc_elem])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array([0, Array([h1_p1, p_p1])])))
    st_root[Name("/ParentTreeNextKey")] = 1

    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
    pdf.Root[Name("/StructTreeRoot")] = st_root

    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _make_blank_untagged_pdf(page_count: int = 1) -> bytes:
    pdf = pikepdf.Pdf.new()
    for _ in range(page_count):
        pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Shared MCID mixed content (inline image, nested paint, painted sibling)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mixed_ops",
    [
        # Direct inline image inside the edited paragraph's MCID
        b"q 10 0 0 10 180 688 cm\nBI /W 2 /H 2 /CS /RGB /BPC 8 ID " + bytes([220, 40, 40] * 4) + b"\nEI\nQ\n",
        # Nested inline image inside /Artifact BMC .. EMC inside the MCID
        b"/Artifact BMC\nq 10 0 0 10 180 688 cm\nBI /W 2 /H 2 /CS /RGB /BPC 8 ID " + bytes([40, 180, 60] * 4) + b"\nEI\nQ\nEMC\n",
        # Nested painted vector inside /Span BMC .. EMC inside the MCID
        b"/Span BMC\nq 0.2 0.2 0.8 rg 72 686 90 1.5 re f Q\nEMC\n",
        # Nested /ActualText is already refused, even without any nested painting
        b"/Span << /ActualText (Prior reading) >> BDC\nEMC\n",
        b"/Span << /E (Prior expansion) >> BDC\nEMC\n",
        # Direct painted vector sibling inside the MCID
        b"q 0.8 0.2 0.2 rg 72 686 90 1.5 re f Q\n",
    ],
)
def test_public_replace_paragraph_refuses_mixed_mcid_inline_and_nested_paint(tmp_path: Path, mixed_ops: bytes):
    src_bytes = _make_tagged_single_page_pdf(p1_extra_inside_mcid=mixed_ops)
    src_path = tmp_path / "mixed_mcid.pdf"
    src_path.write_bytes(src_bytes)

    inspected = native_edit_inspect({"path": str(src_path), "pageIndex": 0, "includePageImage": False})
    target_p = next(p for p in inspected["page"]["paragraphs"] if "Cash balances" in p["text"])
    sibling_p = next(p for p in inspected["page"]["paragraphs"] if "Sibling paragraph" in p["text"])

    with pytest.raises(NativeEditRefusal) as exc_info:
        native_edit_preview({
            "path": str(src_path),
            "expectedSha256": inspected["sha256"],
            "pageIndex": 0,
            "operations": [
                {
                    "kind": "replace_paragraph",
                    "paragraphId": target_p["id"],
                    "text": "Cash balances verified.",
                    "allowExpandIntoClearSpace": True,
                }
            ],
        })
    assert exc_info.value.code == "TAGGED_SHARED_MCID_UNSUPPORTED"
    # Original file is completely preserved
    assert src_path.read_bytes() == src_bytes

    # Control: unchanged clean sibling paragraph in the same PDF still edits cleanly via preview/apply/reopen
    out_path = tmp_path / "sibling_ok.pdf"
    _preview, _applied = _preview_and_apply(
        src_path,
        out_path,
        0,
        [
            {
                "kind": "replace_paragraph",
                "paragraphId": sibling_p["id"],
                "text": "Sibling paragraph updated cleanly.",
                "allowExpandIntoClearSpace": True,
            }
        ],
    )
    reopened_acc = native_edit_inspect_accessibility({"path": str(out_path)})
    assert reopened_acc["validation"]["valid"] is True
    # The mixed-MCID paragraph's inline/nested paint was NOT touched
    with pikepdf.open(out_path) as pdf_after:
        raw_stream = b"".join(s.read_bytes() for s in (
            [pdf_after.pages[0].obj[Name("/Contents")]]
            if isinstance(pdf_after.pages[0].obj[Name("/Contents")], Stream)
            else list(pdf_after.pages[0].obj[Name("/Contents")])
        ))
        assert b"Cash balances agree cleanly." in raw_stream
        if b"BI " in mixed_ops:
            assert b"BI" in raw_stream and b"EI" in raw_stream


@pytest.mark.parametrize(
    ("target_bdc", "prefix", "suffix", "split_streams"),
    [
        (b"/P << /MCID 1 /ActualText (Prior reading) >> BDC\n", b"", b"", False),
        (b"/P << /MCID 1 /Alt (Prior reading) >> BDC\n", b"", b"", False),
        (b"/P << /MCID 1 /E (Prior expansion) >> BDC\n", b"", b"", False),
        (
            b"/P << /MCID 1 >> BDC\n",
            b"/Span << /ActualText (Prior reading) >> BDC\n",
            b"EMC\n",
            False,
        ),
        (
            b"/P << /MCID 1 >> BDC\n",
            b"/Span << /Alt (Prior reading) >> BDC\n/Span BMC\n/Span << >> BDC\n",
            b"EMC\nEMC\nEMC\n",
            False,
        ),
        (
            b"/P << /MCID 1 >> BDC\n",
            b"/Span /Reading BDC\n/Span BMC\n",
            b"EMC\nEMC\n",
            True,
        ),
        (
            b"/P << /MCID 1 >> BDC\n",
            b"/Span << /E (Prior expansion) >> BDC\n",
            b"EMC\n",
            False,
        ),
    ],
    ids=[
        "direct-actual-text", "direct-alt", "direct-expansion", "enclosing-actual-text",
        "enclosing-alt", "named-cross-stream", "enclosing-expansion",
    ],
)
def test_public_tagged_paragraph_refuses_marked_content_overrides(
    tmp_path: Path, target_bdc: bytes, prefix: bytes, suffix: bytes, split_streams: bool,
):
    src_path = tmp_path / "marked_override.pdf"
    out_path = tmp_path / "restricted_edit.pdf"
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        page = pdf.pages[0]
        before, bdc, tail = page.Contents.read_bytes().partition(b"/P << /MCID 1 >> BDC\n")
        body, emc, after = tail.partition(b"EMC\n")
        assert bdc and emc
        chunks = (before + prefix, target_bdc + body + emc, suffix + after)
        if split_streams:
            page.Resources.Properties = Dictionary(Reading=Dictionary(ActualText=String("Prior reading")))
            page.obj.Parent.Resources = page.Resources
            del page.obj.Resources
            page.Contents = Array([pdf.make_stream(chunk) for chunk in chunks])
        else:
            page.Contents = pdf.make_stream(b"".join(chunks))
        pdf.save(src_path)

    src_bytes = src_path.read_bytes()
    inspected = native_edit_inspect({"path": str(src_path), "pageIndex": 0, "includePageImage": False})
    target = next(p for p in inspected["page"]["paragraphs"] if "Cash balances" in p["text"])
    operations = [{"kind": "replace_paragraph", "paragraphId": target["id"], "text": "Cash balances verified."}]
    command = {"path": str(src_path), "expectedSha256": inspected["sha256"], "pageIndex": 0, "operations": operations}

    with pytest.raises(NativeEditRefusal) as preview_refusal:
        native_edit_preview(command)
    assert preview_refusal.value.code == "TAGGED_ACTUAL_TEXT_CONFLICT"

    # A valid ID from an older preview must still pass today's edit checks.
    with pytest.raises(NativeEditRefusal) as apply_refusal:
        native_edit_apply({
            **command,
            "output": str(out_path),
            "previewId": _canonical_preview_id(inspected["sha256"], 0, operations),
        })
    assert apply_refusal.value.code == "TAGGED_ACTUAL_TEXT_CONFLICT"
    assert src_path.read_bytes() == src_bytes
    assert not out_path.exists()

    sibling = next(p for p in inspected["page"]["paragraphs"] if "Sibling paragraph" in p["text"])
    _preview_and_apply(src_path, tmp_path / "sibling_edit.pdf", 0, [
        {"kind": "replace_paragraph", "paragraphId": sibling["id"], "text": "Sibling paragraph updated."},
    ])


def test_marked_content_override_is_scoped_to_its_page(tmp_path: Path):
    src_path = tmp_path / "reused_page_mcid.pdf"
    out_path = tmp_path / "clean_page_edit.pdf"
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        first = pdf.pages[0]
        first.Contents = pdf.make_stream(first.Contents.read_bytes().replace(
            b"/P << /MCID 1 >> BDC", b"/P << /MCID 1 /ActualText (Prior reading) >> BDC", 1,
        ))
        second = pdf.add_blank_page(page_size=(612, 792))
        second.Resources = first.Resources
        second.StructParents = 1
        second.Contents = pdf.make_stream(
            b"/P << /MCID 1 >> BDC\n"
            b"BT /F1 11 Tf 1 0 0 1 72 690 Tm (Other page cash balances.) Tj ET\n"
            b"EMC\n"
        )
        tree = pdf.Root.StructTreeRoot
        document = tree.K[0]
        owner = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=document, Pg=second.obj, K=1))
        document.K.append(owner)
        tree.ParentTree.Nums.extend([1, Array([None, owner])])
        tree.ParentTreeNextKey = 2
        pdf.save(src_path)

    inspected = native_edit_inspect({"path": str(src_path), "pageIndex": 1, "includePageImage": False})
    target = next(p for p in inspected["page"]["paragraphs"] if "Other page" in p["text"])
    _preview_and_apply(src_path, out_path, 1, [
        {"kind": "replace_paragraph", "paragraphId": target["id"], "text": "Other page totals."},
    ])
    with pikepdf.open(out_path) as pdf_after:
        assert b"/ActualText (Prior reading)" in pdf_after.pages[0].Contents.read_bytes()


_LANGUAGE_PARAGRAPH = b"/P << /MCID 1 >> BDC\nBT /F1 11 Tf 72 690 Td (Cash balances agree cleanly.) Tj ET\nEMC\n"


def _write_language_fixture(path: Path, streams: tuple[bytes, ...], structure_language: str | None = None) -> None:
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        page = pdf.pages[0]
        pdf.Root.Lang = String("en-US")
        if structure_language is not None:
            pdf.Root.StructTreeRoot.K[0].K[1].Lang = String(structure_language)
        page.Resources.Properties = Dictionary(French=Dictionary(Lang=String("fr-CA")))
        before, _, body = page.Contents.read_bytes().partition(b"/P << /MCID 1 >> BDC\n")
        _, _, after = body.partition(b"EMC\n")
        after = after.replace(b"/MCID 2", b"/MCID 2 /Lang (de)")
        chunks = list(streams)
        chunks[0] = before + chunks[0]
        chunks[-1] += after
        page.Contents = Array([pdf.make_stream(chunk) for chunk in chunks])
        pdf.save(path)


def _language_edit(path: Path) -> list[dict[str, Any]]:
    inspected = native_edit_inspect({"path": str(path), "pageIndex": 0, "includePageImage": False})
    selected = next(p for p in inspected["page"]["paragraphs"] if "Cash balances" in p["text"])
    return [{"kind": "replace_paragraph", "paragraphId": selected["id"], "text": "Cash balances verified."}]


@pytest.mark.parametrize(
    ("streams", "structure_language", "expected"),
    [
        ((_LANGUAGE_PARAGRAPH.replace(b"/MCID 1", b"/MCID 1 /Lang (fr)"),), None, "fr"),
        ((b"/Span << /Lang (fr-CA) >> BDC\n" + _LANGUAGE_PARAGRAPH + b"EMC\n",), None, "fr-CA"),
        ((b"/Span /French BDC\n/Span BMC\n", _LANGUAGE_PARAGRAPH, b"EMC\nEMC\n"), None, "fr-CA"),
        ((
            b"/P << /MCID 1 /Lang (en) >> BDC\nBT /F1 11 Tf 72 690 Td\n"
            b"/Span /French BDC (Cash balances agree cleanly.) Tj EMC ET\nEMC\n",
        ), None, "fr-CA"),
        ((_LANGUAGE_PARAGRAPH.replace(b"/MCID 1", b"/MCID 1 /Lang ()"),), None, ""),
        ((_LANGUAGE_PARAGRAPH,), "fr", None),
        ((_LANGUAGE_PARAGRAPH,), None, None),
    ],
    ids=["target", "enclosing", "named-cross-stream", "inner-overrides-target", "unknown", "struct-only", "sibling"],
)
def test_tagged_paragraph_preserves_one_marked_language(
    tmp_path: Path, streams: tuple[bytes, ...], structure_language: str | None, expected: str | None,
):
    source = tmp_path / "language.pdf"
    output = tmp_path / "edited.pdf"
    _write_language_fixture(source, streams, structure_language)
    _preview_and_apply(source, output, 0, _language_edit(source))

    with pikepdf.open(output) as pdf:
        properties = {
            int(args[1].MCID): args[1]
            for args, op in pikepdf.parse_content_stream(pdf.pages[0])
            if str(op) == "BDC" and isinstance(args[1], Dictionary) and "/MCID" in args[1]
        }
        emitted = properties[1].get("/Lang")
        assert (str(emitted) if emitted is not None else None) == expected
        assert str(properties[2].Lang) == "de"
        assert str(pdf.Root.Lang) == "en-US"
        struct_lang = pdf.Root.StructTreeRoot.K[0].K[1].get("/Lang")
        assert (str(struct_lang) if struct_lang is not None else None) == structure_language
        assert "Cash balances verified." in next(
            p.text for p in inspect_page(pdf, 0).paragraphs if p.mcids == [1]
        )
        assert any(p.text == "Sibling paragraph remains unchanged." for p in inspect_page(pdf, 0).paragraphs)


@pytest.mark.parametrize(
    "streams",
    [
        (_LANGUAGE_PARAGRAPH.replace(b"/MCID 1", b"/MCID 1 /Lang /fr"),),
        (_LANGUAGE_PARAGRAPH.replace(b"/MCID 1", b"/MCID 1 /Lang (fr--CA)"),),
        (_LANGUAGE_PARAGRAPH.replace(b"(Cash balances agree cleanly.) Tj", b"/Span /Missing BDC (Cash balances agree cleanly.) Tj EMC"),),
        (_LANGUAGE_PARAGRAPH.replace(
            b"(Cash balances agree cleanly.) Tj",
            b"/Span << /Lang (fr) >> BDC (Cash balances ) Tj EMC /Span << /Lang (de) >> BDC (agree cleanly.) Tj EMC",
        ),),
        (_LANGUAGE_PARAGRAPH.replace(
            b"(Cash balances agree cleanly.) Tj", b"/Span /French BDC (Cash balances ) Tj EMC (agree cleanly.) Tj",
        ),),
        (_LANGUAGE_PARAGRAPH + b"/Span /French BDC\n", b"EMC\n"),
    ],
    ids=["wrong-type", "malformed", "unknown-properties", "mixed-languages", "mixed-coverage", "later-open-scope"],
)
def test_tagged_paragraph_refuses_unsafe_marked_languages(tmp_path: Path, streams: tuple[bytes, ...]):
    source = tmp_path / "unsafe_language.pdf"
    _write_language_fixture(source, streams)
    before = source.read_bytes()
    with pytest.raises(NativeEditRefusal) as error:
        native_edit_preview({"path": str(source), "pageIndex": 0, "operations": _language_edit(source)})
    assert error.value.code == "TAGGED_LANGUAGE_CONFLICT"
    assert source.read_bytes() == before


_ARTIFACT_RULE = b"0.5 g 72 600 300 1 re f\n"


def _write_artifact_fixture(path: Path, streams: tuple[bytes, ...]) -> None:
    """Split the page after the first paragraph; streams[0] follows it, streams[-1] precedes the sibling."""
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        page = pdf.pages[0]
        page.Resources.Properties = Dictionary(Deco=Dictionary(Type=Name("/Layout")))
        before, bdc, body = page.Contents.read_bytes().partition(b"/P << /MCID 1 >> BDC\n")
        paragraph, emc, after = body.partition(b"EMC\n")
        assert bdc and emc
        chunks = list(streams)
        chunks[0] = before + bdc + paragraph + emc + chunks[0]
        chunks[-1] += after
        page.Contents = Array([pdf.make_stream(chunk) for chunk in chunks])
        pdf.save(path)


def _scopes_for_mcid(path: Path, mcid: int) -> tuple[bool, str]:
    """Return (inside /Artifact, painted text) for the BDC with this MCID across all content streams."""
    with pikepdf.open(path) as pdf:
        contents = pdf.pages[0].Contents
        streams = [contents] if isinstance(contents, Stream) else list(contents)
        stack: list[tuple[bool, bool]] = []  # (is artifact, is target)
        inside: list[bool] = []
        texts: list[str] = []
        for stream in streams:
            for args, op in pikepdf.parse_content_stream(stream):
                name = str(op)
                if name in ("BMC", "BDC"):
                    props = args[1] if name == "BDC" and isinstance(args[1], Dictionary) else None
                    target = props is not None and "/MCID" in props and int(props.MCID) == mcid
                    stack.append((str(args[0]) == "/Artifact", target))
                    if target:
                        inside.append(any(item[0] for item in stack))
                elif name == "EMC":
                    stack.pop()
                elif name == "Tj" and any(item[1] for item in stack):
                    texts.append(bytes(args[0]).decode("latin-1"))
        assert len(inside) == 1 and not stack
        return inside[0], "".join(texts)


_TEST_PAINTING_OPS = frozenset({"Do", "sh", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "Tj", "TJ", "'", '"'})
_ARTIFACT_RULE_OPS = [
    ("g", ("0.5",), False, True),
    ("re", ("72", "600", "300", "1"), False, True),
    ("f", (), True, True),
]


def _parsed_artifact_ops(path: Path) -> list[tuple[str, tuple[str, ...], bool, bool]]:
    """Return (operator, operands, painting, in artifact) in stream order for ops with artifact scope."""
    with pikepdf.open(path) as pdf:
        contents = pdf.pages[0].Contents
        streams = [contents] if isinstance(contents, Stream) else list(contents)
        stack: list[bool] = []
        found: list[tuple[str, tuple[str, ...], bool, bool]] = []
        for stream in streams:
            for args, op in pikepdf.parse_content_stream(stream):
                name = str(op)
                if name in ("BMC", "BDC"):
                    stack.append(str(args[0]) == "/Artifact")
                elif name == "EMC":
                    stack.pop()
                elif any(stack):
                    found.append((name, tuple(str(arg) for arg in args), name in _TEST_PAINTING_OPS, True))
        assert not stack
        return found


@pytest.mark.parametrize(
    "wrapper",
    [
        (b"/Artifact BMC\n", b"EMC\n"),
        (b"/Artifact << /Type /Layout >> BDC\n", b"EMC\n"),
        (b"/Artifact /Deco BDC\n", b"EMC\n"),
        (b"/Span BMC\n/Artifact BMC\n", b"EMC\nEMC\n"),
        (b"/Artifact /Deco BDC\n/Span BMC\n", b"EMC\nEMC\n"),
    ],
    ids=["bmc", "inline-bdc", "named-bdc", "artifact-in-span", "span-in-artifact"],
)
def test_tagged_paragraph_refuses_artifact_nested_inside_target_mcid(tmp_path: Path, wrapper: tuple[bytes, bytes]):
    source = tmp_path / "nested_artifact.pdf"
    output = tmp_path / "edited.pdf"
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        page = pdf.pages[0]
        page.Resources.Properties = Dictionary(Deco=Dictionary(Type=Name("/Layout")))
        data = page.Contents.read_bytes()
        before, bdc, body = data.partition(b"/P << /MCID 1 >> BDC\n")
        paragraph, emc, after = body.partition(b"EMC\n")
        assert bdc and emc
        page.Contents = pdf.make_stream(before + bdc + wrapper[0] + paragraph + wrapper[1] + emc + after)
        pdf.save(source)
    original = source.read_bytes()
    operations = _language_edit(source)
    with pytest.raises(NativeEditRefusal) as preview_refusal:
        native_edit_preview({"path": str(source), "pageIndex": 0, "operations": operations})
    assert preview_refusal.value.code == "TAGGED_STRUCTURE_UNSAFE"
    assert "Artifact" in preview_refusal.value.message
    with pytest.raises(NativeEditRefusal) as apply_refusal:
        native_edit_apply({
            "path": str(source), "output": str(output), "pageIndex": 0, "operations": operations,
            "expectedSha256": sha256(original).hexdigest(),
            "previewId": _canonical_preview_id(sha256(original).hexdigest(), 0, operations),
        })
    assert apply_refusal.value.code == "TAGGED_STRUCTURE_UNSAFE"
    assert source.read_bytes() == original
    assert not output.exists()


@pytest.mark.parametrize(
    "streams",
    [
        (b"/Artifact BMC\n", _ARTIFACT_RULE + b"EMC\n"),
        (b"/Artifact << /Type /Layout >> BDC\n", _ARTIFACT_RULE + b"EMC\n"),
        (b"/Artifact /Deco BDC\n", _ARTIFACT_RULE + b"EMC\n"),
        (b"/Artifact BMC\n/Span BMC\n", _ARTIFACT_RULE + b"EMC\nEMC\n"),
        (b"/Span BMC\n/Artifact /Deco BDC\n", _ARTIFACT_RULE + b"EMC\nEMC\n"),
    ],
    ids=["bmc", "inline-bdc", "named-bdc", "nested-in-artifact", "artifact-in-span"],
)
def test_tagged_paragraph_refuses_to_enter_open_artifact(tmp_path: Path, streams: tuple[bytes, ...]):
    source = tmp_path / "open_artifact.pdf"
    output = tmp_path / "edited.pdf"
    _write_artifact_fixture(source, streams)
    before = source.read_bytes()
    operations = _language_edit(source)
    with pytest.raises(NativeEditRefusal) as preview_refusal:
        native_edit_preview({"path": str(source), "pageIndex": 0, "operations": operations})
    assert preview_refusal.value.code == "TAGGED_STRUCTURE_UNSAFE"
    assert "Artifact" in preview_refusal.value.message
    with pytest.raises(NativeEditRefusal) as apply_refusal:
        native_edit_apply({
            "path": str(source), "output": str(output), "pageIndex": 0, "operations": operations,
            "expectedSha256": sha256(before).hexdigest(),
            "previewId": _canonical_preview_id(sha256(before).hexdigest(), 0, operations),
        })
    assert apply_refusal.value.code == "TAGGED_STRUCTURE_UNSAFE"
    assert source.read_bytes() == before
    assert not output.exists()


@pytest.mark.parametrize(
    "streams",
    [
        (b"", b""),
        (b"/Artifact BMC\n" + _ARTIFACT_RULE + b"EMC\n",),
        (b"/Artifact << /Type /Layout >> BDC\n/Span BMC\n" + _ARTIFACT_RULE + b"EMC\nEMC\n", b""),
        (b"/Artifact /Deco BDC\n" + _ARTIFACT_RULE + b"EMC\n", b""),
    ],
    ids=["no-decoration", "closed-bmc", "closed-nested-inline", "closed-named"],
)
def test_tagged_paragraph_edit_keeps_real_content_outside_closed_artifacts(tmp_path: Path, streams: tuple[bytes, ...]):
    source = tmp_path / "closed_artifact.pdf"
    output = tmp_path / "edited.pdf"
    _write_artifact_fixture(source, streams)
    _preview_and_apply(source, output, 0, _language_edit(source))
    inside, text = _scopes_for_mcid(output, 1)
    assert inside is False
    assert text == "Cash balances verified."
    # pikepdf reserializes whitespace, so compare parsed operators, operands, order, painting and scope.
    expected = _parsed_artifact_ops(source)
    assert expected == (_ARTIFACT_RULE_OPS if streams[0].startswith(b"/Artifact") else [])
    assert _parsed_artifact_ops(output) == expected
    assert native_edit_inspect_accessibility({"path": str(output)})["validation"]["valid"] is True


def test_tagged_paragraph_edit_leaves_other_page_artifacts_untouched(tmp_path: Path):
    source = tmp_path / "other_page.pdf"
    output = tmp_path / "edited.pdf"
    _write_artifact_fixture(source, (b"/Artifact BMC\n" + _ARTIFACT_RULE + b"EMC\n", b""))
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        extra = pdf.add_blank_page(page_size=(612, 792))
        extra.Contents = pdf.make_stream(b"/Artifact BMC\n" + _ARTIFACT_RULE + b"EMC\n")
        pdf.save(source)
    with pikepdf.open(source) as reopened:
        before_other = reopened.pages[1].Contents.read_bytes()
    _preview_and_apply(source, output, 0, _language_edit(source))
    assert _scopes_for_mcid(output, 1)[0] is False
    with pikepdf.open(output) as pdf:
        assert pdf.pages[1].Contents.read_bytes() == before_other


def test_tagged_paragraph_refuses_target_already_inside_artifact(tmp_path: Path):
    for opener, closer, name in (
        (b"/Artifact BMC\n", b"EMC\n", "bmc"),
        (b"/Artifact << /Type /Layout >> BDC\n", b"EMC\n", "inline"),
        (b"/Artifact /Deco BDC\n/Span BMC\n", b"EMC\nEMC\n", "nested-named"),
    ):
        source = tmp_path / f"target_in_artifact_{name}.pdf"
        with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
            page = pdf.pages[0]
            page.Resources.Properties = Dictionary(Deco=Dictionary(Type=Name("/Layout")))
            data = page.Contents.read_bytes()
            before, bdc, body = data.partition(b"/P << /MCID 1 >> BDC\n")
            paragraph, emc, after = body.partition(b"EMC\n")
            page.Contents = Array([
                pdf.make_stream(before + opener + bdc + paragraph + emc),
                pdf.make_stream(closer + after),
            ])
            pdf.save(source)
        original = source.read_bytes()
        with pytest.raises(NativeEditRefusal) as refusal:
            native_edit_preview({"path": str(source), "pageIndex": 0, "operations": _language_edit(source)})
        assert refusal.value.code == "TAGGED_STRUCTURE_UNSAFE"
        assert "Artifact" in refusal.value.message
        assert source.read_bytes() == original


@pytest.mark.parametrize("level", ["owner", "ancestor"])
def test_tagged_paragraph_refuses_structure_abbreviation_expansion(tmp_path: Path, level: str):
    source = tmp_path / "structure_expansion.pdf"
    with pikepdf.open(BytesIO(_make_tagged_single_page_pdf())) as pdf:
        document = pdf.Root.StructTreeRoot.K[0]
        node = document.K[1] if level == "owner" else document
        node.E = String("Prior expansion")
        pdf.save(source)
    with pytest.raises(NativeEditRefusal) as error:
        native_edit_preview({"path": str(source), "pageIndex": 0, "operations": _language_edit(source)})
    assert error.value.code == "TAGGED_ACTUAL_TEXT_CONFLICT"


# ---------------------------------------------------------------------------
# 2. Blank first-page insert reading order & ambiguous reading-order refusal
# ---------------------------------------------------------------------------


def test_blank_first_page_insert_precedes_page_two_tags_preview_apply_reopen(tmp_path: Path):
    src_bytes = _make_blank_first_page_tagged_pdf()
    src_path = tmp_path / "blank_p0.pdf"
    src_path.write_bytes(src_bytes)

    out_tb = tmp_path / "blank_p0_tb.pdf"
    _preview_and_apply(
        src_path,
        out_tb,
        0,
        [
            {
                "kind": "insert_textbox",
                "role": "P",
                "spec": {"text": "First Page Cover Note", "bbox": [72, 100, 300, 150], "fontSizePt": 12},
            }
        ],
    )
    acc1 = native_edit_inspect_accessibility({"path": str(out_tb)})
    assert acc1["validation"]["valid"] is True
    ro1 = acc1["structure"]["readingOrder"]
    assert [(n["role"], n["pageIndex"]) for n in ro1] == [
        ("Document", None),
        ("P", 0),
        ("H1", 1),
        ("P", 1),
    ]
    assert "First Page Cover Note" in ro1[1]["text"]
    assert "Page Two Heading" in ro1[2]["text"]
    assert "Page two body paragraph." in ro1[3]["text"]

    # Inserting a tagged image on blank first page also precedes page-two tags
    out_img = tmp_path / "blank_p0_img.pdf"
    _preview_and_apply(
        src_path,
        out_img,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": _png_b64(),
                "spec": {"xPt": 72, "yPt": 200, "widthPt": 80, "altText": "Cover logo"},
            }
        ],
    )
    acc2 = native_edit_inspect_accessibility({"path": str(out_img)})
    assert acc2["validation"]["valid"] is True
    ro2 = acc2["structure"]["readingOrder"]
    assert [(n["role"], n["pageIndex"]) for n in ro2] == [
        ("Document", None),
        ("Figure", 0),
        ("H1", 1),
        ("P", 1),
    ]
    assert ro2[1]["altText"] == "Cover logo"


def test_ambiguous_reading_order_insert_safely_refuses(tmp_path: Path):
    # Case A: Multi-page /Sect spanning page 0 and page 1
    pdf = pikepdf.Pdf.new()
    p0 = pdf.add_blank_page(page_size=(612, 792))
    p1 = pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    p0.Resources = Dictionary(Font=Dictionary(F1=font))
    p1.Resources = Dictionary(Font=Dictionary(F1=font))
    p0.StructParents = 0
    p1.StructParents = 1
    p0.Contents = pdf.make_stream(b"/P << /MCID 0 >> BDC BT /F1 11 Tf 1 0 0 1 72 700 Tm (P0) Tj ET EMC\n")
    p1.Contents = pdf.make_stream(b"/P << /MCID 0 >> BDC BT /F1 11 Tf 1 0 0 1 72 700 Tm (P1) Tj ET EMC\n")

    st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
    doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
    sect = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Sect"), P=doc_elem))
    e0 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=sect, Pg=p0.obj, K=0))
    e1 = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=sect, Pg=p1.obj, K=0))
    sect[Name("/K")] = Array([e0, e1])
    doc_elem[Name("/K")] = Array([sect])
    st_root[Name("/K")] = Array([doc_elem])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array([0, Array([e0]), 1, Array([e1])])))
    st_root[Name("/ParentTreeNextKey")] = 2
    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
    pdf.Root[Name("/StructTreeRoot")] = st_root

    spanning_path = tmp_path / "spanning_sect.pdf"
    pdf.save(spanning_path)
    orig_bytes = spanning_path.read_bytes()

    with pytest.raises(NativeEditRefusal) as exc_span:
        native_edit_preview({
            "path": str(spanning_path),
            "pageIndex": 0,
            "operations": [
                {
                    "kind": "insert_textbox",
                    "role": "P",
                    "spec": {"text": "Ambiguous Note", "bbox": [72, 240, 260, 290], "fontSizePt": 11},
                }
            ],
        })
    assert exc_span.value.code == "TAGGED_READING_ORDER_AMBIGUOUS"
    assert spanning_path.read_bytes() == orig_bytes

    # Case B: Pageless /Div before page-two tags when inserting on blank first page
    with pikepdf.open(BytesIO(_make_blank_first_page_tagged_pdf())) as pdf2:
        st2 = pdf2.Root[Name("/StructTreeRoot")]
        doc2 = st2[Name("/K")][0]
        empty_div = pdf2.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Div"), P=doc2, K=Array([])))
        doc2[Name("/K")] = Array([empty_div, *list(doc2[Name("/K")])])
        div_path = tmp_path / "pageless_div.pdf"
        pdf2.save(div_path)

    with pytest.raises(NativeEditRefusal) as exc_div:
        native_edit_preview({
            "path": str(div_path),
            "pageIndex": 0,
            "operations": [
                {
                    "kind": "insert_textbox",
                    "role": "P",
                    "spec": {"text": "Ambiguous Blank Insert", "bbox": [72, 120, 260, 170], "fontSizePt": 11},
                }
            ],
        })
    assert exc_div.value.code == "TAGGED_READING_ORDER_AMBIGUOUS"


# ---------------------------------------------------------------------------
# 3. Historic tagged textbox with H2 role and no local role metadata
# ---------------------------------------------------------------------------


def test_historic_tagged_h2_textbox_without_local_role_preserves_role_id_order_mcid(tmp_path: Path):
    base_bytes = _make_tagged_single_page_pdf()
    inserted, ins_meta = insert_tagged_textbox_bytes(
        base_bytes,
        0,
        {"text": "Historic H2 Heading", "bbox": [72, 300, 280, 360], "fontSizePt": 13},
        role="H2",
        reading_order_index=1,
    )
    tb_id = ins_meta["objectId"]
    tb_mcid = ins_meta["mcid"]

    # Simulate historic PDF where /WPT_EditObjects has NO "role" field for this H2 textbox
    with pikepdf.open(BytesIO(inserted)) as pdf:
        page_obj = pdf.pages[0].obj
        edit_objs = read_page_edit_objects(page_obj)
        assert tb_id in edit_objs
        edit_objs[tb_id].pop("role", None)
        write_page_edit_objects(pdf, page_obj, edit_objs)
        hist_path = tmp_path / "historic_h2.pdf"
        pdf.save(hist_path)

    before_acc = native_edit_inspect_accessibility({"path": str(hist_path)})
    assert before_acc["validation"]["valid"] is True
    before_roles = [n["role"] for n in before_acc["structure"]["readingOrder"]]
    assert before_roles == ["Document", "H1", "H2", "P", "P"]

    out_path = tmp_path / "historic_h2_updated.pdf"
    _preview, applied = _preview_and_apply(
        hist_path,
        out_path,
        0,
        [
            {
                "kind": "update_textbox",
                "objectId": tb_id,
                "patch": {"text": "Updated H2 Heading"},
            }
        ],
    )
    res0 = applied["results"][0]
    assert res0["objectId"] == tb_id
    assert res0["mcid"] == tb_mcid
    assert res0["role"] == "H2"

    # Reopen and confirm structure, BDC tag, metadata, reading order, and unchanged sibling
    after_acc = native_edit_inspect_accessibility({"path": str(out_path)})
    assert after_acc["validation"]["valid"] is True
    ro = after_acc["structure"]["readingOrder"]
    assert [n["role"] for n in ro] == ["Document", "H1", "H2", "P", "P"]
    assert ro[2]["mcids"] == [tb_mcid]
    assert "Updated H2 Heading" in ro[2]["text"]
    assert "Sibling paragraph remains unchanged." in ro[4]["text"]

    with pikepdf.open(out_path) as pdf_after:
        eo_after = read_page_edit_objects(pdf_after.pages[0].obj)
        assert eo_after[tb_id]["id"] == tb_id
        assert eo_after[tb_id]["mcid"] == tb_mcid
        assert eo_after[tb_id]["role"] == "H2"
        st_info = inspect_structure_tree(pdf_after)
        mcid_tags = dict(st_info["streamMcidsByPage"]["0"])
        assert mcid_tags[tb_mcid] == "H2"


# ---------------------------------------------------------------------------
# 4. Partial coordinate patches (xPt alone) & Layout /BBox maintenance/refusal
# ---------------------------------------------------------------------------


def test_partial_x_patch_inherits_y_and_size_for_ordinary_and_tagged_edits_and_maintains_layout_bbox(tmp_path: Path):
    # 4A. Ordinary untagged textbox: changing xPt alone inherits yPt, widthPt, heightPt; sibling untouched
    untagged_path = tmp_path / "untagged_coords.pdf"
    untagged_path.write_bytes(_make_blank_untagged_pdf())

    step1 = tmp_path / "untagged_step1.pdf"
    _p1, a1 = _preview_and_apply(
        untagged_path,
        step1,
        0,
        [
            {
                "kind": "insert_textbox",
                "spec": {"text": "Primary Box", "bbox": [72, 220, 272, 280], "fontSizePt": 12},
            },
            {
                "kind": "insert_textbox",
                "spec": {"text": "Unchanged Sibling Box", "bbox": [72, 420, 272, 480], "fontSizePt": 12},
            },
        ],
    )
    primary_id = a1["results"][0]["objectId"]
    sibling_id = a1["results"][1]["objectId"]

    step2 = tmp_path / "untagged_step2.pdf"
    _p2, a2 = _preview_and_apply(
        step1,
        step2,
        0,
        [
            {
                "kind": "update_textbox",
                "objectId": primary_id,
                "patch": {"xPt": 140.0},
            }
        ],
    )
    assert a2["results"][0]["bbox"] == pytest.approx([140.0, 220.0, 340.0, 280.0], abs=0.05)
    with pikepdf.open(step2) as pdf_u:
        eo_u = read_page_edit_objects(pdf_u.pages[0].obj)
        assert eo_u[primary_id]["bbox"] == pytest.approx([140.0, 220.0, 340.0, 280.0], abs=0.05)
        assert eo_u[sibling_id]["bbox"] == pytest.approx([72.0, 420.0, 272.0, 480.0], abs=0.05)

    # 4B. Tagged textbox: changing xPt alone inherits y/size AND updates /Layout /BBox without mutating shared /A
    tagged_path = tmp_path / "tagged_coords.pdf"
    tagged_path.write_bytes(_make_tagged_single_page_pdf())

    t_step1 = tmp_path / "tagged_step1.pdf"
    _tp1, ta1 = _preview_and_apply(
        tagged_path,
        t_step1,
        0,
        [
            {
                "kind": "insert_textbox",
                "role": "H2",
                "spec": {"text": "Moved Tagged Box", "bbox": [72, 300, 272, 360], "fontSizePt": 12},
            }
        ],
    )
    tb_id = ta1["results"][0]["objectId"]
    tb_mcid = ta1["results"][0]["mcid"]

    # Attach the same indirect /A dict to H1 so we also verify clone-before-mutate on /A
    shared_a_path = tmp_path / "tagged_shared_a.pdf"
    with pikepdf.open(t_step1) as pdf_t:
        st_root = pdf_t.Root[Name("/StructTreeRoot")]
        doc_elem = st_root[Name("/K")][0]
        h1_elem = doc_elem[Name("/K")][0]
        h2_elem = next(k for k in doc_elem[Name("/K")] if str(k.get(Name("/S"))) == "/H2")
        shared_a = pdf_t.make_indirect(Dictionary(O=Name("/Layout"), BBox=Array([72.0, 432.0, 272.0, 492.0])))
        h1_elem[Name("/A")] = shared_a
        h2_elem[Name("/A")] = shared_a
        pdf_t.save(shared_a_path)

    t_step2 = tmp_path / "tagged_step2.pdf"
    _tp2, ta2 = _preview_and_apply(
        shared_a_path,
        t_step2,
        0,
        [
            {
                "kind": "update_textbox",
                "objectId": tb_id,
                "patch": {"xPt": 140.0},
            }
        ],
    )
    assert ta2["results"][0]["bbox"] == pytest.approx([140.0, 300.0, 340.0, 360.0], abs=0.05)
    assert ta2["results"][0]["role"] == "H2"
    assert ta2["results"][0]["mcid"] == tb_mcid

    acc_after = native_edit_inspect_accessibility({"path": str(t_step2)})
    assert acc_after["validation"]["valid"] is True
    with pikepdf.open(t_step2) as pdf_t2:
        st_root2 = pdf_t2.Root[Name("/StructTreeRoot")]
        doc2 = st_root2[Name("/K")][0]
        h1_after = doc2[Name("/K")][0]
        h2_after = next(k for k in doc2[Name("/K")] if str(k.get(Name("/S"))) == "/H2")
        # H2's Layout BBox updated to user-space [140, 792-360=432, 340, 792-300=492]
        assert [float(v) for v in h2_after[Name("/A")][Name("/BBox")]] == pytest.approx([140.0, 432.0, 340.0, 492.0], abs=0.1)
        # Sibling H1's Layout BBox was NOT mutated
        assert [float(v) for v in h1_after[Name("/A")][Name("/BBox")]] == pytest.approx([72.0, 432.0, 272.0, 492.0], abs=0.1)


def test_unsafe_layout_bbox_changes_refused(tmp_path: Path):
    base_bytes = _make_tagged_single_page_pdf()
    inserted, ins_meta = insert_tagged_textbox_bytes(
        base_bytes,
        0,
        {"text": "Guarded Box", "bbox": [72, 300, 272, 360], "fontSizePt": 12},
        role="P",
    )
    tb_id = ins_meta["objectId"]

    # Case 1: Ancestor /Document carries /Layout /BBox -> moving child must refuse
    anc_path = tmp_path / "anc_bbox.pdf"
    with pikepdf.open(BytesIO(inserted)) as pdf:
        doc_elem = pdf.Root[Name("/StructTreeRoot")][Name("/K")][0]
        doc_elem[Name("/A")] = Dictionary(O=Name("/Layout"), BBox=Array([50.0, 50.0, 550.0, 750.0]))
        pdf.save(anc_path)

    with pytest.raises(NativeEditRefusal) as exc_anc:
        native_edit_preview({
            "path": str(anc_path),
            "pageIndex": 0,
            "operations": [{"kind": "update_textbox", "objectId": tb_id, "patch": {"xPt": 140.0}}],
        })
    assert exc_anc.value.code == "TAGGED_LAYOUT_BBOX_UNSAFE"

    # Case 2: /ClassMap /C defines /Layout /BBox -> moving element must refuse
    cls_path = tmp_path / "class_bbox.pdf"
    with pikepdf.open(BytesIO(inserted)) as pdf:
        st_root = pdf.Root[Name("/StructTreeRoot")]
        st_root[Name("/ClassMap")] = Dictionary(
            BoxStyle=Dictionary(O=Name("/Layout"), BBox=Array([72.0, 432.0, 272.0, 492.0]))
        )
        doc_elem = st_root[Name("/K")][0]
        tb_elem = doc_elem[Name("/K")][-1]
        if Name("/A") in tb_elem:
            del tb_elem[Name("/A")]
        tb_elem[Name("/C")] = Name("/BoxStyle")
        pdf.save(cls_path)

    with pytest.raises(NativeEditRefusal) as exc_cls:
        native_edit_preview({
            "path": str(cls_path),
            "pageIndex": 0,
            "operations": [{"kind": "update_textbox", "objectId": tb_id, "patch": {"xPt": 140.0}}],
        })
    assert exc_cls.value.code == "TAGGED_LAYOUT_BBOX_UNSAFE"


# ---------------------------------------------------------------------------
# 5. Tagged figure alt updates, null/None protection, and explicit clear
# ---------------------------------------------------------------------------


def test_tagged_figure_alt_update_persists_structure_and_metadata_and_refuses_null_or_clear(tmp_path: Path):
    src_path = tmp_path / "tagged_fig_src.pdf"
    src_path.write_bytes(_make_tagged_single_page_pdf())

    fig_inserted = tmp_path / "tagged_fig_inserted.pdf"
    _p1, a1 = _preview_and_apply(
        src_path,
        fig_inserted,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": _png_b64((30, 120, 200)),
                "spec": {"xPt": 72, "yPt": 380, "widthPt": 80, "altText": "Initial approval seal"},
            },
            {
                "kind": "insert_image",
                "imageBase64": _png_b64((180, 70, 50)),
                "spec": {"xPt": 240, "yPt": 380, "widthPt": 80, "altText": "Unchanged sibling seal"},
            },
        ],
    )
    fig_obj_id = a1["results"][0]["objectId"]
    fig_mcid = a1["results"][0]["mcid"]
    sib_obj_id = a1["results"][1]["objectId"]
    sib_mcid = a1["results"][1]["mcid"]

    # 5A. Public preview/apply update using returned objectId updates BOTH /StructElem /Alt AND /WPT_EditObjects
    fig_updated = tmp_path / "tagged_fig_updated.pdf"
    _preview_and_apply(
        fig_inserted,
        fig_updated,
        0,
        [
            {
                "kind": "transform_image",
                "objectId": fig_obj_id,
                "patch": {"altText": "Updated firm seal"},
            }
        ],
    )
    acc_u = native_edit_inspect_accessibility({"path": str(fig_updated)})
    assert acc_u["validation"]["valid"] is True
    fig_node = next(n for n in acc_u["structure"]["readingOrder"] if n["role"] == "Figure" and n["mcids"] == [fig_mcid])
    sib_node = next(n for n in acc_u["structure"]["readingOrder"] if n["role"] == "Figure" and n["mcids"] == [sib_mcid])
    assert fig_node["altText"] == "Updated firm seal"
    assert sib_node["altText"] == "Unchanged sibling seal"
    with pikepdf.open(fig_updated) as pdf_u:
        eo_u = read_page_edit_objects(pdf_u.pages[0].obj)
        assert eo_u[fig_obj_id]["altText"] == "Updated firm seal"
        assert eo_u[sib_obj_id]["altText"] == "Unchanged sibling seal"

    # 5B. Public preview/apply update using inspected page image id ("img_...") ALSO updates BOTH structure and edit metadata
    inspected = native_edit_inspect({"path": str(fig_updated), "pageIndex": 0, "includePageImage": False})
    inspected_img = next(im for im in inspected["page"]["images"] if im["mcid"] == fig_mcid)
    fig_updated2 = tmp_path / "tagged_fig_updated2.pdf"
    _preview_and_apply(
        fig_updated,
        fig_updated2,
        0,
        [
            {
                "kind": "transform_image",
                "objectId": inspected_img["id"],
                "patch": {"altText": "Reopened inspect-id seal"},
            }
        ],
    )
    acc_u2 = native_edit_inspect_accessibility({"path": str(fig_updated2)})
    assert acc_u2["validation"]["valid"] is True
    fig_node2 = next(n for n in acc_u2["structure"]["readingOrder"] if n["role"] == "Figure" and n["mcids"] == [fig_mcid])
    assert fig_node2["altText"] == "Reopened inspect-id seal"
    with pikepdf.open(fig_updated2) as pdf_u2:
        eo_u2 = read_page_edit_objects(pdf_u2.pages[0].obj)
        assert eo_u2[fig_obj_id]["altText"] == "Reopened inspect-id seal"

    # 5C. Null / empty / whitespace explicit clear on tagged Figure MUST REFUSE (never stringify "None" or retain stale)
    for bad_alt in (None, "", "   "):
        with pytest.raises(NativeEditRefusal) as exc_alt:
            native_edit_preview({
                "path": str(fig_updated2),
                "pageIndex": 0,
                "operations": [
                    {
                        "kind": "transform_image",
                        "objectId": fig_obj_id,
                        "patch": {"altText": bad_alt},
                    }
                ],
            })
        assert exc_alt.value.code == "ALT_TEXT_REQUIRED"

    # 5D. Untagged image explicit clear (None or "") clears altText cleanly (never "None", never retains old alt)
    untagged = _make_blank_untagged_pdf()
    u1, um1 = insert_image_bytes(
        untagged,
        0,
        _png_bytes(),
        {"xPt": 72, "yPt": 100, "widthPt": 80, "altText": "Obsolete caption"},
    )
    u_null, _ = transform_image_bytes(u1, 0, um1["objectId"], {"altText": None})
    with pikepdf.open(BytesIO(u_null)) as pdf_un:
        eo_un = read_page_edit_objects(pdf_un.pages[0].obj)
        assert "altText" not in eo_un[um1["objectId"]]

    u_empty, _ = transform_image_bytes(u1, 0, um1["objectId"], {"altText": ""})
    with pikepdf.open(BytesIO(u_empty)) as pdf_ue:
        eo_ue = read_page_edit_objects(pdf_ue.pages[0].obj)
        assert "altText" not in eo_ue[um1["objectId"]]


# ---------------------------------------------------------------------------
# 6. Shared & inherited /Resources and nested /XObject table isolation
# ---------------------------------------------------------------------------


def _make_shared_xobject_image(pdf: pikepdf.Pdf, color: tuple[int, int, int] = (20, 60, 180)) -> Stream:
    raw = bytes(color) * 16
    return pdf.make_indirect(
        Stream(
            pdf,
            raw,
            Type=Name("/XObject"),
            Subtype=Name("/Image"),
            Width=4,
            Height=4,
            ColorSpace=Name("/DeviceRGB"),
            BitsPerComponent=8,
        )
    )


def _xobject_names(page_obj: Dictionary) -> set[str]:
    res = resolve_inherited_resources(page_obj)
    if not isinstance(res, Dictionary):
        return set()
    xtbl = res.get(Name("/XObject"))
    if not isinstance(xtbl, Dictionary):
        return set()
    return {str(k).lstrip("/") for k in xtbl.keys()}


def test_image_insert_clones_direct_shared_resources_and_nested_xobject_table(tmp_path: Path):
    # Case 6A: Direct shared indirect /Resources dictionary between Page 0 and Page 1
    pdf = pikepdf.Pdf.new()
    p0 = pdf.add_blank_page(page_size=(612, 792))
    p1 = pdf.add_blank_page(page_size=(612, 792))
    im0 = _make_shared_xobject_image(pdf)
    shared_xobj = pdf.make_indirect(Dictionary(ImShared=im0))
    shared_res = pdf.make_indirect(Dictionary(XObject=shared_xobj))
    p0.obj[Name("/Resources")] = shared_res
    p1.obj[Name("/Resources")] = shared_res
    p0.Contents = pdf.make_stream(b"q 40 0 0 40 72 680 cm /ImShared Do Q\n")
    p1.Contents = pdf.make_stream(b"q 40 0 0 40 72 680 cm /ImShared Do Q\n")
    direct_src = tmp_path / "shared_direct_res.pdf"
    pdf.save(direct_src)

    direct_out = tmp_path / "shared_direct_res_out.pdf"
    _preview, applied = _preview_and_apply(
        direct_src,
        direct_out,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": _png_b64((200, 50, 50)),
                "spec": {"xPt": 220, "yPt": 200, "widthPt": 80},
            }
        ],
    )
    new_xname = applied["results"][0]["xobjectName"]
    with pikepdf.open(direct_out) as pdf_after:
        assert _xobject_names(pdf_after.pages[0].obj) == {"ImShared", new_xname}
        assert _xobject_names(pdf_after.pages[1].obj) == {"ImShared"}

    # Case 6B: Distinct /Resources dicts sharing one nested indirect /XObject table
    pdf2 = pikepdf.Pdf.new()
    q0 = pdf2.add_blank_page(page_size=(612, 792))
    q1 = pdf2.add_blank_page(page_size=(612, 792))
    im1 = _make_shared_xobject_image(pdf2)
    shared_xobj2 = pdf2.make_indirect(Dictionary(ImNested=im1))
    q0.obj[Name("/Resources")] = Dictionary(XObject=shared_xobj2)
    q1.obj[Name("/Resources")] = Dictionary(XObject=shared_xobj2)
    q0.Contents = pdf2.make_stream(b"q 40 0 0 40 72 680 cm /ImNested Do Q\n")
    q1.Contents = pdf2.make_stream(b"q 40 0 0 40 72 680 cm /ImNested Do Q\n")
    nested_src = tmp_path / "shared_nested_xobj.pdf"
    pdf2.save(nested_src)

    nested_out = tmp_path / "shared_nested_xobj_out.pdf"
    _p2, a2 = _preview_and_apply(
        nested_src,
        nested_out,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": _png_b64((50, 180, 70)),
                "spec": {"xPt": 220, "yPt": 200, "widthPt": 80},
            }
        ],
    )
    new_xname2 = a2["results"][0]["xobjectName"]
    with pikepdf.open(nested_out) as pdf_after2:
        assert _xobject_names(pdf_after2.pages[0].obj) == {"ImNested", new_xname2}
        assert _xobject_names(pdf_after2.pages[1].obj) == {"ImNested"}


def test_image_insert_respects_nearest_inherited_resources_without_leaking_to_sibling(tmp_path: Path):
    # Multi-level /Pages tree: root /Pages defines /ImRoot; intermediate /Pages defines /ImNear (nearest!)
    pdf = pikepdf.Pdf.new()
    p0 = pdf.add_blank_page(page_size=(612, 792))
    p1 = pdf.add_blank_page(page_size=(612, 792))
    im_root = _make_shared_xobject_image(pdf, color=(140, 50, 150))
    im_near = _make_shared_xobject_image(pdf)
    root_res = pdf.make_indirect(Dictionary(XObject=pdf.make_indirect(Dictionary(ImRoot=im_root))))
    near_res = pdf.make_indirect(Dictionary(XObject=pdf.make_indirect(Dictionary(ImNear=im_near))))

    root_pages = pdf.Root[Name("/Pages")]
    mid_pages = pdf.make_indirect(
        Dictionary(
            Type=Name("/Pages"),
            Parent=root_pages,
            Kids=Array([p0.obj, p1.obj]),
            Count=2,
            Resources=near_res,
        )
    )
    p0.obj[Name("/Parent")] = mid_pages
    p1.obj[Name("/Parent")] = mid_pages
    if Name("/Resources") in p0.obj:
        del p0.obj[Name("/Resources")]
    if Name("/Resources") in p1.obj:
        del p1.obj[Name("/Resources")]
    root_pages[Name("/Kids")] = Array([mid_pages])
    root_pages[Name("/Count")] = 2
    root_pages[Name("/Resources")] = root_res

    p0.Contents = pdf.make_stream(b"q 40 0 0 40 72 680 cm /ImNear Do Q\n")
    p1.Contents = pdf.make_stream(b"q 40 0 0 40 72 680 cm /ImNear Do Q\n")

    inh_src = tmp_path / "inherited_res.pdf"
    pdf.save(inh_src)
    source_bytes = inh_src.read_bytes()
    source_sha = sha256(source_bytes).hexdigest()

    def direct_xobject_names(node: Dictionary) -> set[str]:
        return {str(key).lstrip("/") for key in node["/Resources"]["/XObject"].keys()}

    with pikepdf.open(inh_src, inherit_page_attributes=False) as original:
        raw_root = original.Root["/Pages"]
        assert len(raw_root["/Kids"]) == 1
        raw_parent = raw_root["/Kids"][0]
        assert raw_parent["/Type"] == Name("/Pages")
        assert raw_parent["/Parent"].objgen == raw_root.objgen
        assert direct_xobject_names(raw_root) == {"ImRoot"}
        assert direct_xobject_names(raw_parent) == {"ImNear"}
        assert len(raw_parent["/Kids"]) == len(original.pages) == 2
        for raw_page, page in zip(raw_parent["/Kids"], original.pages):
            assert raw_page.objgen == page.obj.objgen
            assert raw_page["/Parent"].objgen == raw_parent.objgen
            assert "/Resources" not in raw_page
            assert _xobject_names(raw_page) == {"ImNear"}

    inh_out = tmp_path / "inherited_res_out.pdf"
    _preview, applied = _preview_and_apply(
        inh_src,
        inh_out,
        0,
        [
            {
                "kind": "insert_image",
                "imageBase64": _png_b64((190, 120, 30)),
                "spec": {"xPt": 220, "yPt": 200, "widthPt": 80},
            }
        ],
    )
    new_xname = applied["results"][0]["xobjectName"]
    assert new_xname not in {"ImRoot", "ImNear"}
    assert sha256(inh_src.read_bytes()).hexdigest() == source_sha

    with pikepdf.open(inh_out, inherit_page_attributes=False) as pdf_after:
        assert len(pdf_after.pages) == 2
        # The new name must be local to the edited page.
        assert direct_xobject_names(pdf_after.pages[0].obj) == {"ImNear", new_xname}
        assert _xobject_names(pdf_after.pages[0].obj) == {"ImNear", new_xname}
        assert _xobject_names(pdf_after.pages[1].obj) == {"ImNear"}
        # The serializer may move inherited resources onto the leaves. Any
        # ancestor tables it retains must still contain their original names.
        saved_root = pdf_after.Root["/Pages"]
        for page in pdf_after.pages:
            ancestor = page.obj["/Parent"]
            while ancestor.objgen != saved_root.objgen:
                if "/Resources" in ancestor:
                    assert direct_xobject_names(ancestor) == {"ImNear"}
                ancestor = ancestor["/Parent"]
        if "/Resources" in saved_root:
            assert direct_xobject_names(saved_root) == {"ImRoot"}

    with pdfium.PdfDocument(source_bytes) as original, pdfium.PdfDocument(inh_out) as edited:
        sibling_before = original[1].render(scale=1).to_pil().convert("RGB")
        sibling_after = edited[1].render(scale=1).to_pil().convert("RGB")
        assert sibling_before.getpixel((92, 92)) == (20, 60, 180)
        assert sibling_after.size == sibling_before.size
        assert sibling_after.tobytes() == sibling_before.tobytes()
        target_after = edited[0].render(scale=1).to_pil().convert("RGB")
        assert target_after.getpixel((92, 92)) == (20, 60, 180)
        assert target_after.getpixel((260, 230)) == (190, 120, 30)
