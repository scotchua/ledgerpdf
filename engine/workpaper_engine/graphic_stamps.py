"""Canonical local PNG artwork for reusable workpaper marks."""
import base64
import binascii
import hashlib
import io
import math
import os
import stat
import struct
import zlib

from PIL import Image


MAX_BYTES = 1024 * 1024
MAX_SIDE = 1024
MAX_PIXELS = 524288


def _read_file(path: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Select a regular PNG file of at most 1 MiB.")
        return stream.read(MAX_BYTES + 1)


def _decode_base64(value: str) -> bytes:
    if not isinstance(value, str) or len(value) > ((MAX_BYTES + 2) // 3) * 4:
        raise ValueError("Stamp PNG is too large or missing.")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Stamp PNG has invalid base64 data.") from error


def _canonical_chunks(data: bytes, width: int, height: int) -> bool:
    """Recognize the metadata-free, 8-bit RGBA stream written by LedgerPDF."""
    if data[12:16] != b"IHDR" or data[24:29] != bytes((8, 6, 0, 0, 0)):
        return False
    compressed = bytearray()
    offset = 8
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + length]
        offset += length + 12
        if kind == b"IEND":
            if length != 0 or offset != len(data):
                return False
            expected = height * (1 + 4 * width)
            decoder = zlib.decompressobj()
            try:
                pixels = decoder.decompress(compressed, expected + 1)
            except zlib.error:
                return False
            return len(pixels) == expected and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
        if kind == b"IDAT":
            compressed.extend(payload)
        if kind not in (b"IHDR", b"IDAT"):
            return False
    return False


def _pixels(data: bytes, *, stored: bool = False) -> tuple[Image.Image, str]:
    if len(data) > MAX_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Choose a PNG of at most 1 MiB.")
    with Image.open(io.BytesIO(data), formats=["PNG"]) as source:
        width, height = source.size
        if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
            raise ValueError("Stamp artwork must fit within 1024 × 1024 and 524288 pixels.")
        if source.is_animated:
            raise ValueError("Use a single-frame PNG for a stamp.")
        if stored and (source.mode != "RGBA" or not _canonical_chunks(data, width, height)):
            raise ValueError("Stored stamp artwork must be normalized and contain no metadata.")
        if source.mode.startswith("I;16"):
            transparent_sample = source.info.get("transparency")
            rgba = Image.new("RGBA", source.size)
            # Pillow converts 16-bit grayscale to 8-bit by clipping to 255.
            # Scale the full range and retain any original transparent sample.
            samples = source.get_flattened_data()
            rgba.putdata([(round(value * 255 / 65535),) * 3 + (0 if value == transparent_sample else 255,)
                          for value in samples])
        else:
            rgba = source.convert("RGBA")
    alpha = rgba.getchannel("A")
    if not alpha.getbbox():
        raise ValueError("The stamp contains no visible pixels.")
    # Invisible color channels and original metadata must not travel in the binder.
    transparent = alpha.point(lambda value: 255 if value == 0 else 0)
    if stored and transparent.getbbox():
        hidden = Image.new("RGB", rgba.size)
        hidden.paste(rgba.convert("RGB"), mask=transparent)
        if hidden.getbbox():
            raise ValueError("Stored artwork contains non-canonical invisible pixels.")
    rgba.paste((0, 0, 0, 0), mask=transparent)
    rgba.info.clear()
    digest = hashlib.sha256(b"LedgerPDF graphic v1\0" + struct.pack(">II", width, height) + rgba.tobytes())
    return rgba, digest.hexdigest()


def _encoded_asset(image: Image.Image, asset_id: str, verified_original: dict | None = None) -> dict:
    output = io.BytesIO()
    image.save(output, format="PNG")
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    # A valid canonical PNG from another compressor can be smaller. Keeping
    # its checked, metadata-free bytes allows a near-limit binder to travel.
    if verified_original is not None and len(verified_original["pngBase64"]) < len(encoded):
        return verified_original
    if output.tell() > MAX_BYTES:
        raise ValueError("Normalized stamp is larger than 1 MiB.")
    return {"id": asset_id, "width": image.width, "height": image.height,
            "pngBase64": encoded}


def canonicalize_stamp(command: dict) -> dict:
    if ("path" in command) == ("pngBase64" in command):
        raise ValueError("Specify exactly one stamp PNG file or encoded PNG.")
    data = _read_file(command["path"]) if "path" in command else _decode_base64(command["pngBase64"])
    try:
        return _encoded_asset(*_pixels(data))
    except (OSError, SyntaxError, EOFError, zlib.error, Image.DecompressionBombError) as error:
        raise ValueError("The selected PNG could not be read within the graphic stamp limits.") from error


def _valid_text(value, limit: int) -> bool:
    return isinstance(value, str) and value == value.strip() and 0 < len(value.encode("utf-16-le")) // 2 <= limit and all(
        ord(c) >= 32 and ord(c) != 127 for c in value)


def validate_graphic_mark(mark: dict) -> None:
    if not _valid_text(mark.get("text"), 60) or not _valid_text(mark.get("meaning"), 120):
        raise ValueError("graphic mark needs its placed label and meaning")
    for field, low, high in (("size", 10, 72), ("nx", 0, 1), ("ny", 0, 1)):
        number = mark.get(field)
        if type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high:
            raise ValueError("invalid graphic mark size" if field == "size" else "invalid graphic mark position")


def verified_pixels(asset_id: str, asset: dict) -> Image.Image:
    """Check the pinned pixels even if the surrounding session already validated."""
    if not isinstance(asset, dict) or set(asset) != {"id", "width", "height", "pngBase64"}:
        raise ValueError("Invalid stored graphic stamp artwork.")
    image, actual_id = _pixels(_decode_base64(asset.get("pngBase64")), stored=True)
    if actual_id != asset_id or asset.get("id") != asset_id or any(
            type(asset[key]) is not int for key in ("width", "height")) or (
            asset.get("width"), asset.get("height")) != image.size:
        raise ValueError("The stamp artwork does not match its recorded identity or dimensions.")
    return image


def normalized_graphic_state(session: dict) -> dict:
    """Verify even unused palette artwork before admitting an editable binder."""
    assets = session.get("graphicAssets", {})
    stamps = session.get("graphicStamps", [])
    marks = session.get("marks") or []
    graphics = [m for m in marks if isinstance(m, dict) and m.get("kind") == "graphic"] if isinstance(marks, list) else []
    if not isinstance(assets, dict) or not isinstance(stamps, list) or len(assets) > 32 or len(stamps) > 256:
        raise ValueError("Invalid graphic stamp library or too many assets.")
    if not assets and not stamps and not graphics:
        return session
    if not isinstance(marks, list):
        raise ValueError("Invalid saved graphic marks.")
    if type(session.get("formatVersion")) is not int or session["formatVersion"] < 9:
        raise ValueError("Graphic stamps require binder format 9.")
    encoded = 0
    for asset in assets.values():
        if not isinstance(asset, dict) or not isinstance(asset.get("pngBase64"), str):
            raise ValueError("Invalid stored stamp artwork.")
        encoded += len(asset["pngBase64"])
    if encoded > 8 * 1024 * 1024:
        raise ValueError("Graphic stamp artwork exceeds 8 MiB.")
    normalized = {key: _encoded_asset(verified_pixels(key, asset), key, asset) for key, asset in assets.items()}
    if sum(len(asset["pngBase64"]) for asset in normalized.values()) > 8 * 1024 * 1024:
        raise ValueError("Normalized graphic stamp artwork exceeds 8 MiB.")

    labels = set()
    for stamp in stamps:
        if (not isinstance(stamp, dict) or set(stamp) != {"assetId", "label", "meaning"} or
                not _valid_text(stamp["label"], 60) or not _valid_text(stamp["meaning"], 120) or
                not isinstance(stamp["assetId"], str) or stamp["assetId"] not in assets or stamp["label"] in labels):
            raise ValueError("Invalid graphic stamp definition.")
        labels.add(stamp["label"])
    pages = {p.get("id") for p in session.get("pages", []) if isinstance(p, dict)}
    for mark in graphics:
        validate_graphic_mark(mark)
        if not isinstance(mark.get("assetId"), str) or mark["assetId"] not in assets or mark.get("page") not in pages:
            raise ValueError("A placed graphic stamp has invalid artwork, meaning or page.")
    return {**session, "graphicAssets": normalized}


def normalized_asset(asset: dict) -> dict:
    if not isinstance(asset, dict) or not isinstance(asset.get("id"), str):
        raise ValueError("Missing graphic stamp identity.")
    return _encoded_asset(verified_pixels(asset["id"], asset), asset["id"], asset)


def match_editable_marks(annotations: list, session: dict) -> None:
    """The embedded marks and the artwork a recipient sees must describe the same placements."""
    fields = ("page", "assetId", "text", "meaning", "nx", "ny", "size", "author", "created", "by", "run")

    def placements(rows):
        return [tuple(row.get(key) if key not in ("author", "created", "by", "run") else row.get(key) or ""
                      for key in fields) for row in rows if isinstance(row, dict) and row.get("kind") == "graphic"]

    if placements(annotations) != placements(session.get("marks") or []):
        raise ValueError("Visible graphic stamps differ from the editable binder placements.")
