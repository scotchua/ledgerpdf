"""What an ordinary PDF holds that a saved LedgerPDF file would not.

A save builds a new file from the pages. That is safe beside the original. Over
the original it would destroy whatever the pages do not carry, so the desktop
app asks here first.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary

from .comment_status_copy import has_signed_field


def _filled(value):
    return isinstance(value, (Array, Dictionary)) and len(value) > 0


def replace_check(command):
    """Return `signed`, `blocked` (content that would be lost) and `dropped` (details that would be)."""
    data = Path(command["path"]).read_bytes()
    digest = sha256(data).hexdigest()
    if digest != command.get("expected_sha256"):
        raise ValueError("REPLACE_SOURCE_CHANGED: The original changed after it was opened.")
    blocked, dropped = [], []
    with pikepdf.open(BytesIO(data)) as pdf:
        root = pdf.Root
        names = root.get("/Names")
        names = names if isinstance(names, Dictionary) else Dictionary()
        if pdf.is_encrypted:
            blocked.append("password or permission settings")
        if "/EmbeddedFiles" in names or _filled(root.get("/AF")) or "/Collection" in root:
            blocked.append("attached files")
        layers = root.get("/OCProperties")
        if isinstance(layers, Dictionary) and _filled(layers.get("/OCGs")):
            blocked.append("layers")
        form = root.get("/AcroForm")
        if isinstance(form, Dictionary) and "/XFA" in form:
            blocked.append("a dynamic form")
        if "/JavaScript" in names:
            dropped.append("scripts")
        if "/StructTreeRoot" in root:
            dropped.append("accessibility tags")
        if "/Title" in pdf.docinfo or "/Lang" in root:
            dropped.append("its title and language settings")
        return {"signed": has_signed_field(pdf), "blocked": blocked, "dropped": dropped}
