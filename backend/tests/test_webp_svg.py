"""Tests for webp_svg.py, which traces WebPs into vector paths with vtracer.

webp_svg decodes with Pillow and hands vtracer a PNG, because vtracer's own WebP decoder
fails on lossless and transparent files and reads lossy ones as greyscale. The color and
variant cases pin that.
"""

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import webp_svg

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["logo.webp", "logo.WEBP"])
def test_traces_both_spellings_of_the_extension(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "WEBP")

    summary = webp_svg.convert_webp_to_svg(input_dir, output_dir)

    assert "logo.svg" in summary
    svg = (output_dir / "logo.svg").read_text()
    assert "<svg" in svg
    assert "<path" in svg


def test_colors_survive_the_trace(work_dirs: WorkDirs) -> None:
    """vtracer decoding a lossy WebP itself returned only greys for this image."""
    input_dir, output_dir = work_dirs
    image = Image.new("RGB", (200, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 90, 90), fill=(220, 30, 30))
    draw.ellipse((100, 100, 180, 180), fill=(20, 140, 60))
    image.save(input_dir / "logo.webp", "WEBP", quality=80)

    webp_svg.convert_webp_to_svg(input_dir, output_dir)

    fills = re.findall(r'fill="#([0-9a-fA-F]{6})"', (output_dir / "logo.svg").read_text())
    channels = [[int(f[i:i + 2], 16) for i in (0, 2, 4)] for f in fills]
    assert any(max(rgb) - min(rgb) > 100 for rgb in channels)


@pytest.mark.parametrize("lossless", [False, True])
def test_a_transparent_webp_converts(work_dirs: WorkDirs, lossless: bool) -> None:
    """vtracer's own decoder fails on every transparent WebP and every lossless one."""
    input_dir, output_dir = work_dirs
    image = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((2, 2, 12, 12), fill=(255, 0, 0, 200))
    image.save(input_dir / "clear.webp", "WEBP", lossless=lossless)

    summary = webp_svg.convert_webp_to_svg(input_dir, output_dir)

    assert "clear.svg" in summary
    assert "<path" in (output_dir / "clear.svg").read_text()


def test_an_animated_webp_traces_its_first_frame(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    frames = [Image.new("RGB", (8, 8), color) for color in ("red", "blue")]
    frames[0].save(
        input_dir / "anim.webp", "WEBP", save_all=True, append_images=frames[1:]
    )

    summary = webp_svg.convert_webp_to_svg(input_dir, output_dir)

    assert "anim.svg" in summary
    assert (output_dir / "anim.svg").exists()
