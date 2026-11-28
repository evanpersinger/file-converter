"""Tests for jpg_svg.py, which traces JPGs into vector paths with vtracer.

The quality of the trace is a tuning question, not a unit-test one, and the module
docstring already explains why a JPEG is a poor source. What is tested here is that real
paths come out, the right way up, from every spelling of the extension.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

import jpg_svg

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


def test_the_traced_output_contains_vector_paths(
    work_dirs: WorkDirs, write_image: WriteImage
) -> None:
    """A tracer that silently emitted an empty canvas would still pass every other
    test here, since the file would exist and parse."""
    input_dir, output_dir = work_dirs
    write_image(input_dir / "logo.jpg")

    jpg_svg.convert_jpg_to_svg(input_dir, output_dir)

    svg = (output_dir / "logo.svg").read_text()
    assert "<svg" in svg
    assert "<path" in svg


def test_a_phone_photo_is_traced_the_way_up_it_displays(work_dirs: WorkDirs) -> None:
    """A phone photo is stored sideways with an orientation tag, and vtracer ignores the
    tag, so the canvas would come out sideways."""
    input_dir, output_dir = work_dirs
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (8, 4), "red").save(input_dir / "phone.jpg", "JPEG", exif=exif)

    jpg_svg.convert_jpg_to_svg(input_dir, output_dir)

    svg = (output_dir / "phone.svg").read_text()
    assert svg.lstrip().startswith("<?xml")
    assert 'width="4"' in svg
    assert 'height="8"' in svg


@pytest.mark.parametrize("filename", ["logo.jpg", "logo.jpeg", "logo.JPG", "logo.JPEG"])
def test_picks_up_every_spelling_of_the_extension(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename)

    jpg_svg.convert_jpg_to_svg(input_dir, output_dir)

    assert (output_dir / "logo.svg").exists()
