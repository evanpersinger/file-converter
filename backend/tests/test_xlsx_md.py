"""Tests for xlsx_md.py."""

from pathlib import Path

from openpyxl import Workbook

import xlsx_md

WorkDirs = tuple[Path, Path]


def test_writes_a_headed_table_per_sheet_without_rewriting_cells(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    book = Workbook()
    codes = book.active
    codes.title = "Codes"
    codes.append(["id", "country"])
    codes.append(["007", "NA"])
    scores = book.create_sheet("Scores")
    scores.append(["score"])
    scores.append([92])
    book.save(input_dir / "report.xlsx")

    summary = xlsx_md.convert_xlsx_to_markdown(input_dir, output_dir)

    assert "report.md" in summary
    assert (output_dir / "report.md").read_text(encoding="utf-8") == (
        "## Codes\n\n| id | country |\n| --- | --- |\n| 007 | NA |\n\n"
        "## Scores\n\n| score |\n| --- |\n| 92 |\n"
    )


def test_leaves_out_the_heading_for_a_single_sheet(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    book = Workbook()
    book.active.append(["score"])
    book.save(input_dir / "one.xlsx")

    xlsx_md.convert_xlsx_to_markdown(input_dir, output_dir)

    assert (output_dir / "one.md").read_text(encoding="utf-8") == "| score |\n| --- |\n"
