"""Read bounded PDF snapshots and publish complete, new PDF copies."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
import warnings
from collections.abc import Callable


MAX_SOURCE_BYTES = 128 * 1024 * 1024


def _pdf_path(value: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).suffix.lower() != ".pdf":
        raise ValueError("Choose a PDF file with a .pdf extension.")
    return Path(value).absolute()


def read_source_snapshot(path: str) -> tuple[bytes, str]:
    source = _pdf_path(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Choose a regular PDF file.")
        if info.st_size > MAX_SOURCE_BYTES:
            raise ValueError("Edit a copy supports source PDFs up to 128 MiB.")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise ValueError("The source changed while it was being read. Preview it again.")
    if b"%PDF-" not in data[:1024]:
        raise ValueError("The selected file has no PDF header.")
    return data, hashlib.sha256(data).hexdigest()


def require_current_snapshot(path: str, expected_sha256: str) -> None:
    if read_source_snapshot(path)[1] != expected_sha256:
        raise ValueError("The selected PDF changed. Open it again.")


def _publish_exclusively(temporary: str, destination: Path) -> None:
    if os.name == "nt":
        os.rename(temporary, destination)  # Windows rename refuses existing targets.
        return
    try:
        os.link(temporary, destination)
        return
    except OSError as exc:
        if exc.errno not in {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise
    # Some removable and shared volumes allow an exclusive rename but no
    # hard links. Both operations publish completed bytes under one new name.
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(temporary), os.fsencode(destination)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise ValueError("Choose a folder that supports safely creating a new PDF in one step.")
    if result != 0:
        code = ctypes.get_errno()
        if code in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise ValueError("Choose a folder that supports safely creating a new PDF in one step.")
        raise OSError(code, os.strerror(code), str(destination))


def publish_new_pdf(output: str, data: bytes, *, before_publish: Callable[[], None] | None = None) -> str:
    destination = _pdf_path(output)
    # Prepare all bytes under a private name. The final link is an exclusive
    # publication, including on concurrent saves or when the name is a symlink.
    if os.path.lexists(destination):
        raise FileExistsError("Choose a new filename. The destination already exists.")
    fd, temporary = tempfile.mkstemp(prefix=".ledgerpdf-edit-", dir=destination.parent)
    published = False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if before_publish:
            before_publish()
        _publish_exclusively(temporary, destination)
        published = True
    except FileExistsError:
        raise FileExistsError("Choose a new filename. The destination already exists.") from None
    finally:
        try:
            Path(temporary).unlink(missing_ok=True)
        except OSError:
            if not published:
                raise
            warnings.warn("PDF saved. A temporary working file could not be removed.", RuntimeWarning)
    if os.name != "nt":
        try:
            directory = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            pass  # Some volumes have no directory flush operation.
    return str(destination)
