"""Tests for xlsx_pdf.py. These run the real LibreOffice and are skipped without it."""

import shutil
from pathlib import Path

import fitz
import pytest
from openpyxl import Workbook

import xlsx_pdf

WorkDirs = tuple[Path, Path]

needs_libreoffice = pytest.mark.skipif(
    not any(shutil.which(name) for name in ("libreoffice", "soffice")),
    reason="LibreOffice is not on PATH",
)


@needs_libreoffice
def test_prints_each_sheet_on_one_page_and_refuses_a_file_that_is_not_excel(
    work_dirs: WorkDirs,
) -> None:
    input_dir, output_dir = work_dirs
    book = Workbook()
    book.active.append([f"column{n}" for n in range(30)])  # too wide for a letter page
    book.create_sheet("Second").append(["other"])
    book.save(input_dir / "wide.xlsx")
    (input_dir / "junk.xlsx").write_bytes(b"not an Excel file")

    summary = xlsx_pdf.convert_xlsx_to_pdf(input_dir, output_dir)

    assert "wide.pdf" in summary
    assert "1 failed: junk.xlsx" in summary
    assert not (output_dir / "junk.pdf").exists()
    with fitz.open(output_dir / "wide.pdf") as pdf:
        assert pdf.page_count == 2
        assert "column29" in pdf[0].get_text()
