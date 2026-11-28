"""Tests for webp_jpg.py, which writes each WebP to a JPG.

The transparency and animation cases matter most: JPEG has no alpha, so a plain RGB
conversion can turn transparent areas black, and an animated WebP has to give its first
frame only. Lossless saves keep the test colors exact.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import webp_jpg

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["logo.webp", "logo.WEBP"])
def test_a_webp_becomes_a_jpg(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "WEBP")

    summary = webp_jpg.convert_webp_to_jpg(input_dir, output_dir)

    assert "logo.jpg" in summary
    with Image.open(output_dir / "logo.jpg") as converted:
        assert converted.format == "JPEG"


def test_transparent_areas_come_out_white(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    image = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((15, 15, 25, 25), fill=(255, 0, 0, 255))
    image.save(input_dir / "clear.webp", "WEBP", lossless=True)

    webp_jpg.convert_webp_to_jpg(input_dir, output_dir)

    with Image.open(output_dir / "clear.jpg") as converted:
        assert min(converted.getpixel((2, 2))) > 240


def test_an_animated_webp_gives_only_its_first_frame(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    frames = [Image.new("RGB", (40, 40), color) for color in ("red", "lime", "blue")]
    frames[0].save(
        input_dir / "anim.webp",
        "WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        lossless=True,
    )

    webp_jpg.convert_webp_to_jpg(input_dir, output_dir)

    assert [path.name for path in output_dir.iterdir()] == ["anim.jpg"]
    with Image.open(output_dir / "anim.jpg") as converted:
        red, green, blue = converted.getpixel((20, 20))
    assert red > 200 and green < 50 and blue < 50
