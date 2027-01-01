"""Tests for xlsx_csv.py.

A workbook can hold things a CSV cannot: several sheets, formulas, formatting. What
this converter does when it meets them is the interesting part, since a CSV that comes
out looking fine is indistinguishable from one that quietly lost half the file.
"""

from pathlib import Path

import openpyxl
import pandas as pd
import pytest

import xlsx_csv

WorkDirs = tuple[Path, Path]


# Batch contract


def test_reports_when_input_is_empty(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    assert (
        xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)
        == "No Excel files found in input folder"
    )


def test_reports_when_the_file_is_already_a_csv(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "data.csv").write_text("a\n1\n", encoding="utf-8")

    assert xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir) == "That file is already in csv format"


def test_converts_a_single_workbook(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    pd.DataFrame({"a": [1, 2], "b": [3, 4]}).to_excel(input_dir / "data.xlsx", index=False)

    summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert "data.csv" in summary
    assert (output_dir / "data.csv").read_text(encoding="utf-8") == "a,b\n1,3\n2,4\n"


def test_converts_several_workbooks(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    pd.DataFrame({"a": [1]}).to_excel(input_dir / "one.xlsx", index=False)
    pd.DataFrame({"b": [2]}).to_excel(input_dir / "two.xlsx", index=False)

    summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert "Converted 2 file(s)" in summary
    assert sorted(p.name for p in output_dir.iterdir()) == ["one.csv", "two.csv"]


def test_a_file_that_is_not_a_workbook_is_reported_rather_than_raised(
    work_dirs: WorkDirs,
) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "broken.xlsx").write_bytes(b"this is not a workbook")

    summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert summary.startswith("No files converted. 1 failed:")
    assert "broken.xlsx" in summary


def test_one_bad_file_does_not_stop_the_good_ones(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    pd.DataFrame({"a": [1]}).to_excel(input_dir / "good.xlsx", index=False)
    (input_dir / "broken.xlsx").write_bytes(b"this is not a workbook")

    summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert "good.csv" in summary
    assert "1 failed" in summary
    assert (output_dir / "good.csv").exists()


def test_the_row_index_is_not_written_as_a_column(work_dirs: WorkDirs) -> None:
    """index=False on both legs, otherwise every round trip grows an extra unnamed
    column on the left."""
    input_dir, output_dir = work_dirs
    pd.DataFrame({"a": [1, 2]}).to_excel(input_dir / "data.xlsx", index=False)

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert (output_dir / "data.csv").read_text(encoding="utf-8").splitlines()[0] == "a"


# What a CSV cannot hold


def test_every_sheet_reaches_the_output(work_dirs: WorkDirs) -> None:
    """pd.read_excel reads only the first sheet unless told otherwise. A three-sheet
    workbook converts with no error and no warning, and two thirds of the data is
    simply not in the output file."""
    input_dir, output_dir = work_dirs
    path = input_dir / "book.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="First", index=False)
        pd.DataFrame({"b": [2]}).to_excel(writer, sheet_name="Second", index=False)
        pd.DataFrame({"c": [3]}).to_excel(writer, sheet_name="Third", index=False)

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    written = "".join(p.read_text(encoding="utf-8") for p in output_dir.iterdir())
    assert "a" in written
    assert "b" in written
    assert "c" in written


def test_unicode_survives(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    pd.DataFrame({"word": ["café", "日本語"]}).to_excel(
        input_dir / "data.xlsx", index=False
    )

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    text = (output_dir / "data.csv").read_text(encoding="utf-8")
    assert "café" in text
    assert "日本語" in text


def test_each_sheet_gets_its_own_named_file(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    path = input_dir / "book.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="First", index=False)
        pd.DataFrame({"b": [2]}).to_excel(writer, sheet_name="Second", index=False)

    summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert sorted(p.name for p in output_dir.iterdir()) == [
        "book_First.csv",
        "book_Second.csv",
    ]
    assert (output_dir / "book_First.csv").read_text(encoding="utf-8") == "a\n1\n"
    assert (output_dir / "book_Second.csv").read_text(encoding="utf-8") == "b\n2\n"
    assert "Converted 2 file(s)" in summary


def test_literal_text_and_repeated_headers_in_a_workbook(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    book = openpyxl.Workbook()
    book.active.append(["a", "a", None, "code"])
    book.active.append(["NA", "null", None, "00123"])
    book.save(input_dir / "book.xlsx")

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert (output_dir / "book.csv").read_text(encoding="utf-8") == (
        "a,a,,code\nNA,null,,00123\n"
    )


def test_colliding_sheet_names_keep_every_grid(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    with pd.ExcelWriter(input_dir / "book.xlsx") as writer:
        for i, name in enumerate(["A<B", "A>B", "a_b", "A_B_2"]):
            pd.DataFrame({"value": [i]}).to_excel(writer, sheet_name=name, index=False)

    # Converting the same workbook again replaces its outputs in place.
    for _ in range(2):
        summary = xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)
        assert "Converted 4 file(s)" in summary
        outputs = {p.name: p.read_text(encoding="utf-8") for p in output_dir.iterdir()}
        assert outputs["book_A_B.csv"] == "value\n0\n"
        assert outputs["book_A_B_2.csv"] == "value\n1\n"
        assert sorted(outputs.values()) == [f"value\n{i}\n" for i in range(4)]


def test_a_single_sheet_workbook_keeps_the_plain_name(work_dirs: WorkDirs) -> None:
    """Naming every output after its sheet would rename the common case to serve the
    rare one, so a one-sheet workbook still produces book.csv."""
    input_dir, output_dir = work_dirs
    pd.DataFrame({"a": [1]}).to_excel(input_dir / "book.xlsx", sheet_name="Only", index=False)

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert [p.name for p in output_dir.iterdir()] == ["book.csv"]


@pytest.mark.parametrize(
    ("sheet_name", "expected"),
    [
        ("Q1 Sales", "Q1 Sales"),
        ("2024/2025", "2024_2025"),
        (r"a\b", "a_b"),
        ("what?", "what_"),
        ("...", "sheet"),
    ],
)
def test_sheet_names_are_made_safe_for_a_filename(sheet_name: str, expected: str) -> None:
    """Excel allows characters in a tab name that would break the path or, with a
    slash, write the CSV somewhere other than the output folder entirely."""
    assert xlsx_csv._safe_name(sheet_name) == expected


def test_a_sheet_named_with_a_separator_stays_inside_the_output_folder(
    work_dirs: WorkDirs,
) -> None:
    input_dir, output_dir = work_dirs
    path = input_dir / "book.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="Q1", index=False)
        pd.DataFrame({"b": [2]}).to_excel(writer, sheet_name="24-25", index=False)

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    assert all(p.parent == output_dir for p in output_dir.iterdir())


def test_date_only_cells_have_no_time_part(work_dirs: WorkDirs) -> None:
    import datetime

    input_dir, output_dir = work_dirs
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["when", "stamp"])
    ws.append([datetime.datetime(2024, 1, 5), datetime.datetime(2024, 1, 5, 13, 30)])
    wb.save(input_dir / "d.xlsx")

    xlsx_csv.convert_xlsx_to_csv(input_dir, output_dir)

    lines = (output_dir / "d.csv").read_text().splitlines()
    assert lines[1] == "2024-01-05,2024-01-05 13:30:00"
