import base64
import hashlib
import io
import json

import pikepdf
import pytest
from PIL import Image, PngImagePlugin

from workpaper_engine import session_store
from workpaper_engine.graphic_stamps import canonicalize_stamp, match_editable_marks, normalized_asset, verified_pixels


def artwork(*, comment=None, hidden=(0, 0, 0), visible=(100, 90, 20)):
    image = Image.new("RGBA", (4, 2), (*hidden, 0))
    image.putpixel((1, 0), (*visible, 180))
    meta = PngImagePlugin.PngInfo()
    if comment:
        meta.add_text("Comment", comment)
    output = io.BytesIO()
    image.save(output, format="PNG", pnginfo=meta)
    return base64.b64encode(output.getvalue()).decode()


def test_canonical_identity_and_local_source(tmp_path):
    custom = artwork(comment="private palette name", hidden=(11, 22, 33))
    path = tmp_path / "workpaper.png"
    path.write_bytes(base64.b64decode(custom))
    clean = canonicalize_stamp({"pngBase64": artwork()})
    assert canonicalize_stamp({"path": str(path)}) == clean
    assert canonicalize_stamp({"pngBase64": artwork(visible=(99, 90, 20))})["id"] != clean["id"]
    assert verified_pixels(clean["id"], clean).getpixel((0, 0)) == (0, 0, 0, 0)
    for unclean in (custom, artwork(hidden=(11, 22, 33)), artwork(comment="private")):
        with pytest.raises(ValueError):
            verified_pixels(clean["id"], {**clean, "pngBase64": unclean})
    with pytest.raises(ValueError):
        canonicalize_stamp({"path": str(path), "pngBase64": artwork()})
    path.write_bytes(bytes(1024 * 1024 + 1))
    with pytest.raises(ValueError):
        canonicalize_stamp({"path": str(path)})


@pytest.mark.parametrize("size,opaque", [((3, 4), False), ((1025, 1), True), ((1024, 513), True)])
def test_refuse_invisible_or_oversize_artwork(size, opaque):
    image = Image.new("RGBA", size, (0, 32, 45, 255 if opaque else 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    with pytest.raises(ValueError):
        canonicalize_stamp({"pngBase64": base64.b64encode(buffer.getvalue()).decode()})


def test_grayscale_range_and_portable_encoding():
    image = Image.new("I;16", (3, 1))
    for x, value in enumerate((0, 32768, 65535)):
        image.putpixel((x, 0), value)
    output = io.BytesIO()
    image.save(output, format="PNG")
    asset = canonicalize_stamp({"pngBase64": base64.b64encode(output.getvalue()).decode()})
    pixels = verified_pixels(asset["id"], asset)
    assert [pixels.getpixel((x, 0))[0] for x in range(3)] == [0, 128, 255]
    alternate = io.BytesIO()
    pixels.save(alternate, format="PNG", compress_level=0)
    assert normalized_asset({**asset, "pngBase64": base64.b64encode(alternate.getvalue()).decode()}) == asset


def test_visible_and_editable_marks_agree():
    mark = {"kind": "graphic", "page": "p", "text": "RC", "meaning": "Recalculated"}
    match_editable_marks([mark], {"marks": [{**mark, "author": "", "id": "mk_1"}]})
    with pytest.raises(ValueError, match="differ"):
        match_editable_marks([{**mark, "meaning": "Changed"}], {"marks": [mark]})


@pytest.mark.parametrize("version,memory", [(9, None), (10, 0)])
def test_preserve_damaged_palette_and_good_redundant_anchor(version, memory):
    asset = canonicalize_stamp({"pngBase64": artwork()})
    state = {"formatVersion": version, "pages": [{"id": "p1"}], "graphicAssets": {asset["id"]: asset},
             "graphicStamps": [{"label": "RC", "meaning": "Recalculated", "assetId": asset["id"]}]}
    if memory is not None:
        state["calculatorMemoryCents"] = memory
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        session_store.embed_session(pdf, state)
        assert session_store.read_session(pdf)["session"] == state
        # Unused palette entries also travel inside an editable file. Alter
        # the stored dimensions in an otherwise intact synthetic envelope.
        envelope = json.loads(session_store._read_catalog_attachment(pdf))
        damaged = envelope["session"]
        damaged["graphicAssets"][asset["id"]]["height"] += 1
        body = json.dumps(damaged, sort_keys=True, separators=(",", ":")).encode()
        envelope["payload_sha256"] = hashlib.sha256(body).hexdigest()
        payload = json.dumps(envelope).encode()
        broken = session_store._new_spec(pdf, payload)
        pdf.attachments[session_store.PAYLOAD_NAME] = broken
        recovered = session_store.read_session(pdf)
        assert recovered["anchor"] == "page" and recovered["payload_intact"] and recovered["session"] == state
        pdf.pages[0].obj.AF = pikepdf.Array([broken.obj])
        refused = session_store.read_session(pdf)
        assert refused["found"] and not refused["payload_intact"]
        assert "session" not in refused
        with pytest.raises(ValueError):
            session_store.embed_session(pdf, damaged)
        assert session_store._read_catalog_attachment(pdf) == payload


def test_graphics_still_require_at_least_format_nine():
    asset = canonicalize_stamp({"pngBase64": artwork()})
    state = {"formatVersion": 8, "pages": [], "graphicAssets": {asset["id"]: asset},
             "graphicStamps": [{"label": "RC", "meaning": "Recalculated", "assetId": asset["id"]}]}
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError, match="format 9"):
            session_store.embed_session(pdf, state)


def test_unreadable_existing_carriers_are_recognized_as_damaged():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        assert session_store.read_session(pdf)["found"] is False
        broken = session_store._new_spec(pdf, b"incomplete review payload")
        pdf.attachments[session_store.PAYLOAD_NAME] = broken
        pdf.pages[0].obj.AF = pikepdf.Array([broken.obj])
        refused = session_store.read_session(pdf)
        assert refused["found"] and not refused["payload_intact"]
        assert "session" not in refused
        assert session_store._read_catalog_attachment(pdf) == b"incomplete review payload"


@pytest.mark.parametrize("version", [1, 7, 8])
def test_intact_pre_graphics_binders_report_valid_checksum(version):
    # The envelope version is independent of the editable model version.
    session = {"formatVersion": version, "sources": [], "pages": [], "seq": 0}
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        assert session_store.read_session(pdf)["found"] is False
        session_store.embed_session(pdf, session)
        reopened = session_store.read_session(pdf)
        assert reopened["found"] and reopened["payload_intact"] and reopened["session"] == session
