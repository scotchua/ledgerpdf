"""A picture that cannot be drawn is refused when it is added, not later at Save."""

import pytest
from PIL import Image

from workpaper_engine.probe import probe_pdf


@pytest.mark.parametrize("name", ["cut off.jpg", "cut off.png"])
def test_a_cut_off_picture_is_refused(tmp_path, name):
    path = tmp_path / name
    Image.effect_noise((600, 600), 80).save(path)
    assert probe_pdf(str(path))["n_pages"] == 1
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    with pytest.raises(ValueError, match="damaged or incomplete"):
        probe_pdf(str(path))
