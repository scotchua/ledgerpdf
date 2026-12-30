#!/usr/bin/env python3
"""Generate and independently validate synthetic PDFs for the reader intake gate."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess

import pikepdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

LIMIT_BYTES = 128 * 1024 * 1024
PAGE_TEXT = "LedgerPDF synthetic intake fixture"
FIXTURE_PASSWORD = "synthetic-intake-unlock"
WHITESPACE_CHUNK = b"\n" * (1024 * 1024)


def ordinary_pdf() -> bytes:
    stream = io.BytesIO()
    canvas = Canvas(stream, pagesize=letter, pageCompression=0, invariant=1)
    canvas.setTitle("Synthetic reader intake")
    canvas.setFont("Helvetica-Bold", 18)
    canvas.drawString(72, 696, PAGE_TEXT)
    canvas.showPage()
    canvas.save()
    return stream.getvalue()


def write_exact_pdf(base: bytes, output: Path, size: int) -> None:
    marker = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*\Z", base)
    if marker is None:
        raise ValueError("Missing classic PDF cross-reference pointer")
    original_xref = int(marker.group(1))
    if not base.startswith(b"xref\n", original_xref):
        raise ValueError("Expected a classic PDF cross-reference table")

    prefix = base[:original_xref]
    table_and_trailer = base[original_xref : marker.start()]
    # Add legal whitespace ahead of the cross-reference table. Object offsets
    # remain unchanged; startxref points to the relocated table.
    pointer_size = len(f"startxref\n{size}\n%%EOF\n")
    padding_size = size - len(prefix) - len(table_and_trailer) - pointer_size
    pointer = f"startxref\n{len(prefix) + padding_size}\n%%EOF\n".encode("ascii")
    if padding_size < 0 or len(pointer) != pointer_size:
        raise ValueError("Cannot fit the PDF at the requested size")

    with output.open("xb") as stream:
        stream.write(prefix)
        chunks, remainder = divmod(padding_size, len(WHITESPACE_CHUNK))
        for _ in range(chunks):
            stream.write(WHITESPACE_CHUNK)
        stream.write(WHITESPACE_CHUNK[:remainder])
        stream.write(table_and_trailer)
        stream.write(pointer)


def run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}
    )


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate(directory: Path) -> None:
    missing = directory / "Missing.pdf"
    require(not os.path.lexists(missing), "Missing.pdf must be absent")
    print("PASS Missing.pdf is absent")

    locked = directory / "Locked.pdf"
    locked_without_password = run("pdfinfo", str(locked))
    require(
        locked_without_password.returncode != 0
        and "incorrect password" in locked_without_password.stderr.lower(),
        "Locked.pdf must require a user password",
    )
    locked_with_password = run("pdfinfo", "-upw", FIXTURE_PASSWORD, str(locked))
    require(
        locked_with_password.returncode == 0
        and re.search(r"^Encrypted:\s+yes\b", locked_with_password.stdout, re.MULTILINE) is not None
        and re.search(r"^Pages:\s+1$", locked_with_password.stdout, re.MULTILINE) is not None,
        "Locked.pdf must be an encrypted one-page PDF",
    )
    clear_text = run("pdftotext", "-upw", FIXTURE_PASSWORD, str(locked), "-")
    require(
        clear_text.returncode == 0 and not clear_text.stderr and PAGE_TEXT in clear_text.stdout,
        "Locked.pdf must contain the expected text once unlocked",
    )
    print("PASS Locked.pdf requires a password and contains the readable synthetic page")

    for name, size in (("Boundary.pdf", LIMIT_BYTES), ("Oversize.pdf", LIMIT_BYTES + 1)):
        path = directory / name
        require(path.stat().st_size == size, f"{name} must be exactly {size} bytes")
        info = run("pdfinfo", str(path))
        require(
            info.returncode == 0 and not info.stderr
            and re.search(r"^Pages:\s+1$", info.stdout, re.MULTILINE) is not None,
            f"Poppler did not open {name} as a single page without diagnostics",
        )
        text = run("pdftotext", str(path), "-")
        require(
            text.returncode == 0 and not text.stderr and PAGE_TEXT in text.stdout,
            f"Poppler did not extract the expected text from {name}",
        )
        print(f"PASS {name}: readable single-page PDF, exactly {size:,} bytes")

    for name in ("Boundary.pdf", "Oversize.pdf", "Locked.pdf"):
        with (directory / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        print(f"{digest}  {name}")


def generate(directory: Path) -> None:
    directory.mkdir()
    base = ordinary_pdf()
    write_exact_pdf(base, directory / "Boundary.pdf", LIMIT_BYTES)
    write_exact_pdf(base, directory / "Oversize.pdf", LIMIT_BYTES + 1)
    with pikepdf.open(io.BytesIO(base)) as pdf, (directory / "Locked.pdf").open("xb") as locked:
        pdf.save(
            locked,
            encryption=pikepdf.Encryption(
                owner="synthetic-intake-fixture-owner", user=FIXTURE_PASSWORD
            ),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not args.verify_only:
        generate(args.directory)
    validate(args.directory)


if __name__ == "__main__":
    main()
