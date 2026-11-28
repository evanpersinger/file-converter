"""Tests for heic_pdf.py, which writes each HEIC to a one-page PDF at 100 DPI."""

from collections.abc import Callable
from pathlib import Path

import fitz
import pytest

import heic_pdf

WorkDirs = tuple[Path, Path]
WriteImage = Callable[..., Path]


@pytest.mark.parametrize("filename", ["photo.heic", "photo.HEIC"])
def test_a_heic_becomes_a_single_page_pdf(
    work_dirs: WorkDirs, write_image: WriteImage, filename: str
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / filename, "HEIF")

    summary = heic_pdf.convert_heic_to_pdf(input_dir, output_dir)

    assert "photo.pdf" in summary
    with fitz.open(output_dir / "photo.pdf") as document:
        assert document.page_count == 1
