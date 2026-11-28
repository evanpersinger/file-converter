"""Tests for png_jpg.py, which writes each PNG to a JPG.

The transparency case matters most: JPEG has no alpha, so a plain RGB conversion can turn
transparent areas black.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import png_jpg

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["logo.png", "logo.PNG"])
def test_a_png_becomes_a_jpg(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "PNG")

    summary = png_jpg.convert_png_to_jpg(input_dir, output_dir)

    assert "logo.jpg" in summary
    with Image.open(output_dir / "logo.jpg") as converted:
        assert converted.format == "JPEG"


def test_transparent_areas_come_out_white(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    image = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((15, 15, 25, 25), fill=(255, 0, 0, 255))
    image.save(input_dir / "clear.png", "PNG")

    png_jpg.convert_png_to_jpg(input_dir, output_dir)

    with Image.open(output_dir / "clear.jpg") as converted:
        assert min(converted.getpixel((2, 2))) > 240
