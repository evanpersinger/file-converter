"""Tests for png_svg.py, which traces PNGs into vector paths with vtracer.

PNG is a source format that actually suits tracing. What is tested here is that real
paths come out, and that extension spellings, transparency and orientation tags work.
"""

import re
from collections.abc import Callable
from pathlib import Path

import pytest

import png_svg

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


def test_traces_a_single_png(work_dirs: WorkDirs, write_image: WriteImage) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / "logo.png", "PNG")

    summary = png_svg.convert_png_to_svg(input_dir, output_dir)

    assert "logo.svg" in summary
    svg = (output_dir / "logo.svg").read_text()
    assert "<svg" in svg
    assert "<path" in svg


@pytest.mark.parametrize("filename", ["logo.png", "logo.PNG"])
def test_picks_up_both_spellings_of_the_extension(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "PNG")

    png_svg.convert_png_to_svg(input_dir, output_dir)

    assert (output_dir / "logo.svg").exists()


def test_transparency_does_not_break_the_trace(work_dirs: WorkDirs) -> None:
    """PNG carries an alpha channel and JPG does not, so this is the one input shape
    png_svg can be handed that jpg_svg never sees."""
    from PIL import Image

    input_dir, output_dir = work_dirs
    Image.new("RGBA", (8, 8), (255, 0, 0, 128)).save(input_dir / "clear.png", "PNG")

    summary = png_svg.convert_png_to_svg(input_dir, output_dir)

    assert "clear.svg" in summary
    assert "<svg" in (output_dir / "clear.svg").read_text()


def test_a_tagged_png_is_traced_the_way_up_it_displays(work_dirs: WorkDirs) -> None:
    """vtracer ignores the orientation tag, so a PNG stored sideways would trace as stored."""
    from PIL import Image

    input_dir, output_dir = work_dirs
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (20, 40), "red").save(input_dir / "tagged.png", "PNG", exif=exif)

    png_svg.convert_png_to_svg(input_dir, output_dir)

    assert re.search(r'width="40"\s+height="20"', (output_dir / "tagged.svg").read_text())
