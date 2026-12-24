"""Write a sanitized copy of a PDF, removing metadata, scripts, and attachments."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, PasswordError

from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot


class SanitizeRefusal(ValueError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")


def _unsupported(detail):
    raise SanitizeRefusal("SANITIZE_UNSUPPORTED_PDF", detail)


def sanitize_copy(command: dict) -> dict:
    path = command.get("path")
    output_path = command.get("output_path")
    if not isinstance(path, str) or not isinstance(output_path, str):
        raise SanitizeRefusal("SANITIZE_INVALID_INPUT", "Provide source and output paths.")
    output = Path(output_path)
    if output.suffix.lower() != ".pdf":
        raise SanitizeRefusal("SANITIZE_INVALID_OUTPUT", "Output path must end with .pdf.")
    if not output.parent.is_dir():
        raise SanitizeRefusal("SANITIZE_INVALID_OUTPUT", "Output directory does not exist.")
    if output.exists():
        raise SanitizeRefusal("SANITIZE_OUTPUT_EXISTS", "Output file already exists.")

    try:
        data, _digest = read_pdf_snapshot(path, operation="Sanitize copy",
                                         expected=command.get("expected_sha256"))
    except OSError:
        raise SanitizeRefusal("SANITIZE_SOURCE_CHANGED", "The saved source is no longer available.") from None
    except ValueError as exc:
        _unsupported(str(exc))

    original_hash = sha256(data).hexdigest()

    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except PasswordError:
        raise SanitizeRefusal("SANITIZE_ENCRYPTED", "Encrypted PDFs cannot be sanitized.") from None
    except pikepdf.PdfError as exc:
        raise SanitizeRefusal("SANITIZE_UNSUPPORTED_PDF", str(exc)) from exc
    try:
        if pdf.is_encrypted:
            raise SanitizeRefusal("SANITIZE_ENCRYPTED", "Encrypted PDFs cannot be sanitized.")

        root = pdf.Root
        if "/Perms" in root:
            raise SanitizeRefusal("SANITIZE_SIGNED", "Signed PDFs cannot be sanitized.")
        acroform = root.get("/AcroForm")
        if isinstance(acroform, Dictionary):
            sig_flags = acroform.get("/SigFlags")
            if isinstance(sig_flags, (int, float)) and sig_flags:
                raise SanitizeRefusal("SANITIZE_SIGNED", "Signed PDFs cannot be sanitized.")

        counts = {
            "info": 0,
            "metadata": 0,
            "open_action": 0,
            "catalog_aa": 0,
            "page_aa": 0,
            "annot_aa": 0,
            "names_js": 0,
            "names_embedded": 0,
            "catalog_af": 0,
            "file_attachment": 0,
            "action_removed": 0,
        }

        # 1. Remove document Info dictionary entries
        if pdf.docinfo is not None:
            info_keys = list(pdf.docinfo.keys())
            counts["info"] = len(info_keys)
            for key in info_keys:
                del pdf.docinfo[key]

        # 2. Remove catalog /Metadata stream
        if "/Metadata" in root:
            del root["/Metadata"]
            counts["metadata"] = 1

        # 3. Remove catalog /OpenAction and /AA
        if "/OpenAction" in root:
            del root["/OpenAction"]
            counts["open_action"] = 1
        if "/AA" in root:
            del root["/AA"]
            counts["catalog_aa"] = 1

        # 4. Remove /AA on every page and annotation
        for page in pdf.pages:
            page_obj = page.obj
            if "/AA" in page_obj:
                del page_obj["/AA"]
                counts["page_aa"] += 1
            annots = page_obj.get("/Annots")
            if isinstance(annots, Array):
                for annot in list(annots):
                    if not isinstance(annot, Dictionary):
                        continue
                    if "/AA" in annot:
                        del annot["/AA"]
                        counts["annot_aa"] += 1

        # 5. Remove /Names /JavaScript and /Names /EmbeddedFiles
        names = root.get("/Names")
        if isinstance(names, Dictionary):
            if "/JavaScript" in names:
                del names["/JavaScript"]
                counts["names_js"] = 1
            if "/EmbeddedFiles" in names:
                del names["/EmbeddedFiles"]
                counts["names_embedded"] = 1

        # 6. Remove catalog /AF
        if "/AF" in root:
            del root["/AF"]
            counts["catalog_af"] = 1

        # 7. Remove FileAttachment annotations and strip dangerous actions
        for page in pdf.pages:
            page_obj = page.obj
            annots = page_obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            new_annots = Array()
            for annot in annots:
                if not isinstance(annot, Dictionary):
                    new_annots.append(annot)
                    continue
                subtype = annot.get("/Subtype")
                if subtype == Name.FileAttachment:
                    counts["file_attachment"] += 1
                    continue  # remove annotation
                for action_key in ("/A", "/JS"):
                    action = annot.get(action_key)
                    if isinstance(action, Dictionary):
                        s = action.get("/S")
                        if s in (Name.JavaScript, Name.Launch, Name.SubmitForm, Name.ImportData, Name.URI):
                            del annot[action_key]
                            counts["action_removed"] += 1
                new_annots.append(annot)
            page_obj["/Annots"] = new_annots

        # Check for optional content
        optional_content = "/OCProperties" in root

        # Write output
        buffer = BytesIO()
        pdf.save(buffer, deterministic_id=True)
        out_data = buffer.getvalue()

        def _check_source_unchanged():
            try:
                current_data = Path(path).read_bytes()
            except OSError:
                raise SanitizeRefusal("SANITIZE_SOURCE_CHANGED", "The saved source is no longer available.") from None
            if sha256(current_data).hexdigest() != original_hash:
                raise SanitizeRefusal("SANITIZE_SOURCE_MODIFIED", "Source was modified during sanitization.")

        try:
            published = publish_new_pdf(str(output), out_data, before_publish=_check_source_unchanged)
        except FileExistsError:
            raise SanitizeRefusal("SANITIZE_OUTPUT_EXISTS", "Output file already exists.") from None

        return {
            "output_path": published,
            "removed": counts,
            "optional_content": optional_content,
        }
    finally:
        pdf.close()
