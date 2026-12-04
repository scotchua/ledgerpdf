"""Recover the exact parent bytes of an edited copy to another new PDF."""
from __future__ import annotations

from io import BytesIO
import pikepdf

from .edit_copy import read_edit_provenance
from .edit_copy_io import publish_new_pdf, read_source_snapshot, require_current_snapshot


def restore_edit_copy(command: dict) -> dict:
    derived, current_hash = read_source_snapshot(command["path"])
    if current_hash != command.get("expectedSha256"):
        raise ValueError("The edited copy changed. Open it again before restoring.")
    with pikepdf.open(BytesIO(derived)) as pdf:
        provenance = read_edit_provenance(pdf)
    if not provenance:
        raise ValueError("This file has no LedgerPDF edit record.")
    original, parent_hash = read_source_snapshot(command["originalPath"])
    if parent_hash != provenance["parentSha256"]:
        raise ValueError("The selected original does not match the recorded parent revision.")
    def check_inputs() -> None:
        require_current_snapshot(command["path"], current_hash)
        require_current_snapshot(command["originalPath"], parent_hash)

    destination = publish_new_pdf(command["output"], original, before_publish=check_inputs)
    return {"output": destination, "outputSha256": parent_hash, "parentSha256": parent_hash}
