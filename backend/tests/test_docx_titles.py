"""Check the document title in both Pandoc fragment formats."""

from pathlib import Path

import pytest
from docx import Document

from docx_md import convert_docx_to_markdown
from docx_txt import convert_docx_to_text


@pytest.mark.parametrize("title", [True, False])
@pytest.mark.parametrize("subtitle", [True, False])
def test_word_title_styles(
    work_dirs: tuple[Path, Path], title: bool, subtitle: bool
) -> None:
    input_dir, output_dir = work_dirs
    doc = Document()
    if title:
        doc.add_paragraph("Garden plan", style="Title")
    if subtitle:
        doc.add_paragraph("Winter edition", style="Subtitle")
    doc.add_heading("Plants", level=1)
    doc.add_paragraph("Redbud")
    doc.save(input_dir / "garden.docx")

    convert_docx_to_markdown(input_dir, output_dir)
    convert_docx_to_text(input_dir, output_dir)

    for suffix, prefix in [("md", "# "), ("txt", "")]:
        expected = []
        if title:
            expected.append(prefix + "Garden plan")
        if subtitle:
            expected.append("Winter edition")
        expected.extend([prefix + "Plants", "Redbud"])
        result = (output_dir / f"garden.{suffix}").read_text(encoding="utf-8")
        assert result.strip().split("\n\n") == expected


def test_repeated_title_paragraphs(work_dirs: tuple[Path, Path]) -> None:
    input_dir, output_dir = work_dirs
    doc = Document()
    doc.add_paragraph("Garden", style="Title")
    doc.add_paragraph("Plan", style="Title")
    doc.add_paragraph("Body")
    doc.save(input_dir / "plan.docx")

    convert_docx_to_text(input_dir, output_dir)

    text = (output_dir / "plan.txt").read_text(encoding="utf-8")
    assert text.split() == ["Garden", "Plan", "Body"]
