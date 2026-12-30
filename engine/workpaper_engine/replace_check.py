"""What an ordinary PDF holds that a saved LedgerPDF file would not.

A save builds a new file from the pages. That is safe beside the original. Over
the original it would destroy whatever the pages do not carry, so the desktop
app asks here first.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Stream

from .comment_status_copy import has_signature

MAX_DEPTH = 8
# These lead away from an annotation, to its page or to another annotation.
ELSEWHERE = {"/P", "/Parent", "/Popup", "/IRT", "/Dest", "/A", "/AA"}


def _filled(value):
    return isinstance(value, (Array, Dictionary)) and len(value) > 0


def _attached(value, follow, depth=0):
    """The attachments under this object. `follow` also goes through references to other objects.

    Two attachments can hold the same bytes under different names, so each one
    is known by its name and description as well as by the file inside it.
    """
    if depth > MAX_DEPTH or not isinstance(value, (Array, Dictionary, Stream)):
        return set()
    found = set()
    if not isinstance(value, Array):
        files = value.get("/EF")
        if isinstance(files, Dictionary):
            says = tuple(sorted((key, str(said)) for key, said in value.items()
                                if not isinstance(said, (Array, Dictionary, Stream))))
            found |= {(says, file.objgen) for file in files.values()}
    children = list(value) if isinstance(value, Array) else [
        child for key, child in value.items() if key not in ELSEWHERE]
    for child in children:
        if isinstance(child, (Array, Dictionary, Stream)) and (follow or not child.is_indirect):
            found |= _attached(child, follow, depth + 1)
    return found


def replace_check(command):
    """Return `signed`, `blocked` (content that would be lost) and `dropped` (details that would be).

    `kept_pages` are the original's pages (0-based) still in the document. A file
    attached to one of those is saved with it.
    """
    data = Path(command["path"]).read_bytes()
    digest = sha256(data).hexdigest()
    if digest != command.get("expected_sha256"):
        raise ValueError("REPLACE_SOURCE_CHANGED: The original changed after it was opened.")
    kept_pages = set(command.get("kept_pages") or [])
    blocked, dropped = [], []
    with pikepdf.open(BytesIO(data)) as pdf:
        root = pdf.Root
        names = root.get("/Names")
        names = names if isinstance(names, Dictionary) else Dictionary()
        if pdf.is_encrypted:
            blocked.append("password or permission settings")
        kept, every = set(), set()
        for index, page in enumerate(pdf.pages):
            if index in kept_pages:
                kept |= _attached(page.obj.get("/Annots"), True) | _attached(page.obj.get("/AF"), True)
        for obj in pdf.objects:
            every |= _attached(obj, False)
        if "/EmbeddedFiles" in names or _filled(root.get("/AF")) or "/Collection" in root or every - kept:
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
        return {"signed": has_signature(pdf), "blocked": blocked, "dropped": dropped}
