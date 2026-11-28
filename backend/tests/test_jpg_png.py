"""Tests for jpg_png.py, the thin Pillow-backed JPG -> PNG converter.

Pillow's encoding is not what is under test. What is: every spelling of the extension is
picked up, and a CMYK JPEG converts.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

import jpg_png

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["photo.jpg", "photo.jpeg", "photo.JPG", "photo.JPEG"])
def test_picks_up_every_spelling_of_the_extension(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename)

    jpg_png.convert_jpg_to_png(input_dir, output_dir)

    assert (output_dir / "photo.png").exists()


def test_converts_a_cmyk_jpg(work_dirs: WorkDirs) -> None:
    """PNG has no CMYK mode, so saving a CMYK JPEG as-is failed with
    "cannot write mode CMYK as PNG"."""
    input_dir, output_dir = work_dirs
    Image.new("CMYK", (8, 8), (0, 255, 255, 0)).save(input_dir / "print.jpg", "JPEG")

    jpg_png.convert_jpg_to_png(input_dir, output_dir)

    with Image.open(output_dir / "print.png") as img:
        assert img.format == "PNG"
        assert img.mode == "RGB"
        red, green, blue = img.getpixel((4, 4))
        assert red > 200 and green < 60 and blue < 60
