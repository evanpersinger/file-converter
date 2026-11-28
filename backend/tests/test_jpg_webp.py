"""Tests for jpg_webp.py, which writes each JPG to a WebP.

WebP is lossy at quality 95, so the color check allows some drift.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

import jpg_webp

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["photo.jpg", "photo.JPG", "photo.jpeg"])
def test_a_jpg_becomes_a_webp(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "JPEG")

    summary = jpg_webp.convert_jpg_to_webp(input_dir, output_dir)

    assert "photo.webp" in summary
    with Image.open(output_dir / "photo.webp") as converted:
        assert converted.format == "WEBP"


def test_the_picture_keeps_its_colors(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    Image.new("RGB", (40, 40), (255, 0, 0)).save(input_dir / "red.jpg", "JPEG")

    jpg_webp.convert_jpg_to_webp(input_dir, output_dir)

    with Image.open(output_dir / "red.webp") as converted:
        red, green, blue = converted.convert("RGB").getpixel((20, 20))
    assert red > 230 and green < 25 and blue < 25
