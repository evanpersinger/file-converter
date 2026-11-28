"""Tests for html_pdf.py, which prints one HTML file to PDF with headless Chrome.

It has its own loop rather than convert_files: it returns True or False and prints.
"""

from pathlib import Path

import fitz
import pytest

import html_pdf
import html_svg

WorkDirs = tuple[Path, Path]

needs_chrome = pytest.mark.skipif(
    not Path(html_svg.CHROME_PATH).exists(), reason="Google Chrome is not installed"
)


def test_a_pdf_path_is_refused(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs

    assert html_pdf.convert_html_to_pdf("doc.pdf", None, input_dir, output_dir) is False
    assert "already in pdf format" in capsys.readouterr().out


def test_a_missing_file_gives_false(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs

    assert html_pdf.convert_html_to_pdf("ghost.html", None, input_dir, output_dir) is False
    assert "not found" in capsys.readouterr().out


@needs_chrome
def test_a_page_becomes_a_pdf_with_its_css_applied(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "page.html").write_text(
        "<html><head><style>.hidden { display: none }</style></head>"
        '<body><h1>Hello page</h1><p>Some body text</p><p class="hidden">Not shown</p>'
        "</body></html>",
        encoding="utf-8",
    )

    assert html_pdf.convert_html_to_pdf("page.html", None, input_dir, output_dir) is True

    with fitz.open(output_dir / "page.pdf") as pdf:
        text = pdf[0].get_text()
    assert "Hello page" in text and "Some body text" in text
    assert "Not shown" not in text
