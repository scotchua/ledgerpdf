"""Read bounded PDF snapshots and publish complete, new PDF copies."""
from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import sys
import tempfile
import warnings
from collections.abc import Callable


from .pdf_snapshot import MAX_SOURCE_BYTES, pdf_path, read_pdf_snapshot


def read_source_snapshot(path: str) -> tuple[bytes, str]:
    return read_pdf_snapshot(path, operation="Edit a copy")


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
    destination = pdf_path(output)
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
