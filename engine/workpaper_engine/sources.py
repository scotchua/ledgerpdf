"""Turning a non-PDF source into the pages it becomes.

The app's renderer speaks PDF: PDF.js is handed the source bytes and draws
them. A spreadsheet's bytes are a ZIP, so it drew "Invalid PDF structure" —
the import, the text and the export all worked, and only the thing a person
actually looks at did not.

Materializing here means the window shows EXACTLY the pages that will be
exported, rather than a separate preview that could drift from the binder.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import tempfile
from pathlib import Path

from . import documents, images, sheets


@contextlib.contextmanager
def as_imported(path: str, sha256: str | None):
    """A private copy of `path`, only if it still holds the bytes that were imported.

    Checking the name and then opening it again could read another file. With no
    recorded digest there is nothing to hold it to, so the path is used as it is.
    """
    if sha256 is None:
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="wpt-read-") as folder:
        copy = Path(folder) / Path(path).name
        digest = hashlib.sha256()
        with open(path, "rb") as held, open(copy, "xb") as out:
            while block := held.read(1024 * 1024):
                digest.update(block)
                out.write(block)
        if digest.hexdigest() != sha256:
            raise ValueError(
                f"{Path(path).name} changed after it was added to this binder, so its figures are not shown. "
                "Restore the original file, or add the changed file again and use its new pages.")
        yield str(copy)


def materialized_pdf_bytes(path: str) -> bytes:
    """Render a document, spreadsheet or image into its binder page geometry."""
    if documents.is_doc(path):
        made = documents.doc_to_pdf(path)
    elif sheets.is_sheet(path):
        made = sheets.sheet_to_pdf(path)
    elif images.is_image(path):
        made = images.image_to_pdf(path)
    else:
        raise ValueError(f"already a PDF, read it directly: {path}")
    buffer = io.BytesIO()
    with made as pdf:
        pdf.save(buffer)
    return buffer.getvalue()


def materialize_source(path: str) -> str:
    """Base64 PDF bytes for the renderer's JSON transport."""
    return base64.b64encode(materialized_pdf_bytes(path)).decode("ascii")
