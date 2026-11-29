"""Tests for md_html.py. These run the real pandoc, so they need it installed."""

from pathlib import Path

import md_html

WorkDirs = tuple[Path, Path]


def test_writes_a_whole_page_with_mathml_and_a_title(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "notes.md").write_text("# Heading\n\n$\\frac{1}{2}$\n", encoding="utf-8")

    summary = md_html.convert_markdown_to_html(input_dir, output_dir)

    assert "notes.html" in summary
    page = (output_dir / "notes.html").read_text(encoding="utf-8")
    assert "<title>notes</title>" in page
    assert "Heading</h1>" in page
    assert "<mfrac>" in page


def test_keeps_the_curly_quotes_of_a_windows_1252_file(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "notes.md").write_bytes("café “quoted”\n".encode("cp1252"))

    md_html.convert_markdown_to_html(input_dir, output_dir)

    page = (output_dir / "notes.html").read_text(encoding="utf-8")
    assert "café “quoted”" in page
