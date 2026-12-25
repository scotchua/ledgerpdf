"""Read and fingerprint the same bounded bytes for native PDF operations."""
from hashlib import sha256
import os
from pathlib import Path
import stat


MAX_SOURCE_BYTES = 128 * 1024 * 1024


def pdf_path(value: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).suffix.lower() != ".pdf":
        raise ValueError("Choose a PDF file with a .pdf extension.")
    return Path(value).absolute()


def read_pdf_snapshot(value: str, *, operation: str, expected: str | None = None) -> tuple[bytes, str]:
    """The file's bytes and fingerprint. With `expected`, any other file at that path is refused."""
    path = pdf_path(value)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Choose a regular PDF file.")
        if before.st_size > MAX_SOURCE_BYTES:
            raise ValueError(f"{operation} supports PDFs up to 128 MiB.")
        data = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
        if (len(data) != before.st_size or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise ValueError("The PDF changed while it was being read. Select it again.")
    if b"%PDF-" not in data[:1024]:
        raise ValueError("The selected file has no PDF header.")
    digest = sha256(data).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError("This PDF changed after it was opened. Open it again, then make the copy.")
    return data, digest
