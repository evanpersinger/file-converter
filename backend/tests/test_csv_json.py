"""Tests for csv_json.py."""

import json
from pathlib import Path

import csv_json

WorkDirs = tuple[Path, Path]


def test_types_a_column_only_when_no_value_would_be_rewritten(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    # A blank line and a trailing comma hold nothing, so neither adds a row or fails.
    (input_dir / "scores.csv").write_text(
        "id,score,passed\n007,91.5,true\n\n042,,false,\n", encoding="utf-8"
    )

    summary = csv_json.convert_csv_to_json(input_dir, output_dir)

    assert "scores.json" in summary
    assert json.loads((output_dir / "scores.json").read_text(encoding="utf-8")) == [
        {"id": "007", "score": 91.5, "passed": True},
        {"id": "042", "score": None, "passed": False},
    ]


def test_semicolon_csv_keeps_quoted_newlines_and_skips_blank_rows(tmp_path: Path) -> None:
    source = tmp_path / "people.csv"
    source.write_bytes(b'\xef\xbb\xbfname;note\r\n\r\nAda;"one;\r\ntwo"\r\n')
    assert csv_json.csv_to_data(source) == [{"name": "Ada", "note": "one;\r\ntwo"}]


def test_fails_rather_than_drop_values_past_the_last_header(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "wide.csv").write_text("a,b\n1,2,3\n", encoding="utf-8")

    summary = csv_json.convert_csv_to_json(input_dir, output_dir)

    assert "line 2 has more values than there are headers" in summary
    assert not (output_dir / "wide.json").exists()
