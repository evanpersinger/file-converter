"""Tests for docx_txt.py. These run the real pandoc, so they need it installed."""

from pathlib import Path

from docx import Document

import docx_txt

WorkDirs = tuple[Path, Path]


def test_writes_plain_text_without_markdown_or_wrapped_lines(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    long_line = " ".join(["word"] * 40)
    doc = Document()
    doc.add_heading("Notes", level=1)
    doc.add_paragraph("This is ").add_run("bold").bold = True
    doc.add_paragraph(long_line)
    doc.save(input_dir / "notes.docx")

    summary = docx_txt.convert_docx_to_text(input_dir, output_dir)

    assert "notes.txt" in summary
    text = (output_dir / "notes.txt").read_text(encoding="utf-8")
    assert "Notes" in text
    assert "# Notes" not in text
    assert "This is bold" in text
    assert long_line in text
