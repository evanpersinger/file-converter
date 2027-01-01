"""Tests for csv_md.py, which writes each CSV as a pipe-delimited Markdown table."""

from pathlib import Path

import pytest

import csv_md

WorkDirs = tuple[Path, Path]


@pytest.mark.parametrize("filename", ["data.csv", "data.CSV"])
def test_a_csv_becomes_a_markdown_table(work_dirs: WorkDirs, filename: str) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / filename).write_text("name,age\nAda,36\nGrace,45\n", encoding="utf-8")

    summary = csv_md.convert_csv_to_markdown(input_dir, output_dir)

    assert "data.md" in summary
    assert (output_dir / "data.md").read_text(encoding="utf-8") == (
        "| name | age |\n| --- | --- |\n| Ada | 36 |\n| Grace | 45 |\n"
    )


def test_a_header_only_csv_gives_the_header_and_separator(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "data.csv").write_text("name,age\n", encoding="utf-8")

    csv_md.convert_csv_to_markdown(input_dir, output_dir)

    assert (output_dir / "data.md").read_text(encoding="utf-8") == (
        "| name | age |\n| --- | --- |\n"
    )


def test_a_quoted_comma_stays_in_one_cell(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "data.csv").write_text('name,age\n"Lovelace, Ada",36\n', encoding="utf-8")

    csv_md.convert_csv_to_markdown(input_dir, output_dir)

    assert "| Lovelace, Ada | 36 |" in (output_dir / "data.md").read_text(encoding="utf-8")


def _convert(tmp_path: Path, raw: bytes) -> str:
    source = tmp_path / "t.csv"
    source.write_bytes(raw)
    return csv_md.csv_to_markdown(source)


def test_empty_file_gives_empty_string(tmp_path: Path) -> None:
    assert _convert(tmp_path, b"") == ""


def test_bom_does_not_leak_into_first_header(tmp_path: Path) -> None:
    assert _convert(tmp_path, b"\xef\xbb\xbfname,note\na,b\n").startswith("| name | note |")


def test_pipe_in_a_cell_is_escaped(tmp_path: Path) -> None:
    assert "| a\\|b | c |" in _convert(tmp_path, b"x,y\na|b,c\n")


def test_newline_in_a_cell_becomes_br(tmp_path: Path) -> None:
    assert "| line1<br>line2 |" in _convert(tmp_path, b'x\n"line1\nline2"\n')


def test_short_rows_are_padded(tmp_path: Path) -> None:
    assert _convert(tmp_path, b"name,note\nshort\n").splitlines()[-1] == "| short |  |"


def test_a_windows_1252_csv_is_read(tmp_path: Path) -> None:
    """Excel's plain "CSV" save is not UTF-8. Reading it used to fail with
    "'utf-8' codec can't decode byte 0xe9"."""
    assert "| José | Zürich |" in _convert(tmp_path, "name,city\nJosé,Zürich\n".encode("cp1252"))


def test_a_semicolon_csv_gets_one_column_per_field(tmp_path: Path) -> None:
    """Excel in many European locales saves CSV with semicolons."""
    assert _convert(tmp_path, b"name;city\nAda;Paris\n").startswith("| name | city |")


def test_only_leading_blank_lines_are_skipped(tmp_path: Path) -> None:
    raw = b"\n\nname,city\nAda,Paris\n\nGrace,London,UK\n,,\n\n"
    assert _convert(tmp_path, raw) == (
        "| name | city |  |\n| --- | --- | --- |\n"
        "| Ada | Paris |  |\n|  |  |  |\n| Grace | London | UK |\n|  |  |  |\n|  |  |  |\n"
    )


@pytest.mark.parametrize("header", [b"notes; optional", b'"notes; optional"'])
def test_a_semicolon_in_one_column_does_not_split_it(tmp_path: Path, header: bytes) -> None:
    assert _convert(tmp_path, header + b"\nhello\n") == "| notes; optional |\n| --- |\n| hello |\n"


def test_punctuation_in_headers_does_not_outvote_the_data(tmp_path: Path) -> None:
    raw = b"first; optional,last; optional\nAda,Lovelace\n"
    assert _convert(tmp_path, raw).startswith("| first; optional | last; optional |")


@pytest.mark.parametrize("punctuation", [";", "\t"])
def test_unquoted_comma_in_header_wins_even_with_a_wide_row(tmp_path: Path, punctuation: str) -> None:
    raw = "name,colours (first; second)\nSam,red; blue\nKim,green; pink\nLee,black; white,extra note\n"
    expected = (
        "| name | colours (first; second) |  |\n| --- | --- | --- |\n"
        "| Sam | red; blue |  |\n| Kim | green; pink |  |\n| Lee | black; white | extra note |\n"
    )
    assert _convert(tmp_path, raw.replace(";", punctuation).encode()) == expected.replace(";", punctuation)


def test_quoted_fields_break_a_tie_between_tabs_and_semicolons(tmp_path: Path) -> None:
    raw = b'item\tcolour; shade\n"two\twords"\tblue; teal\n'
    assert _convert(tmp_path, raw) == "| item | colour; shade |\n| --- | --- |\n| two\twords | blue; teal |\n"


def test_quoted_delimiters_and_line_breaks_do_not_decide_the_separator(tmp_path: Path) -> None:
    raw = b'\r\n"last, ""first""\r\nname";city\r\n"Smith, Ada";Paris\r\n'
    assert _convert(tmp_path, raw) == (
        '| last, "first"<br>name | city |\n| --- | --- |\n| Smith, Ada | Paris |\n'
    )


def test_a_utf_16_csv_is_reported_not_converted(work_dirs: WorkDirs) -> None:
    """UTF-16 text is full of NUL bytes. Reading it as Windows-1252 wrote them into the
    table and still reported success."""
    input_dir, output_dir = work_dirs
    (input_dir / "data.csv").write_bytes("name,city\nJosé,Zürich\n".encode("utf-16"))

    summary = csv_md.convert_csv_to_markdown(input_dir, output_dir)

    assert summary.startswith("No files converted. 1 failed: data.csv")
    assert not (output_dir / "data.md").exists()
