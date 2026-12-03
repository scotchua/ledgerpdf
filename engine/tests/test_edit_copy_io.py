"""An edited or restored PDF appears under a new name only after verification."""
import errno
import os
import sys

import pytest

from workpaper_engine import edit_copy_io


def test_changed_source_cancels_publication_and_cleans_staging(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "copy.pdf"
    source.write_bytes(b"%PDF-first")
    _, digest = edit_copy_io.read_source_snapshot(str(source))
    source.write_bytes(b"%PDF-later")
    with pytest.raises(ValueError, match="changed"):
        edit_copy_io.publish_new_pdf(str(output), b"%PDF-output", before_publish=lambda:
                                     edit_copy_io.require_current_snapshot(str(source), digest))
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == b"%PDF-later"


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="POSIX exclusive rename")
def test_volume_without_hard_links_preserves_concurrent_file(tmp_path, monkeypatch):
    def no_hard_links(*_):
        raise OSError(errno.ENOTSUP, "no hard links")

    monkeypatch.setattr(os, "link", no_hard_links)
    output = tmp_path / "copy.pdf"
    edit_copy_io.publish_new_pdf(str(output), b"%PDF-first")
    assert output.read_bytes() == b"%PDF-first"
    assert output.stat().st_mode & 0o077 == 0
    second = tmp_path / "second.pdf"
    with pytest.raises(FileExistsError):
        edit_copy_io.publish_new_pdf(str(second), b"%PDF-loser", before_publish=lambda:
                                     second.write_bytes(b"%PDF-winner"))
    assert second.read_bytes() == b"%PDF-winner"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["copy.pdf", "second.pdf"]
