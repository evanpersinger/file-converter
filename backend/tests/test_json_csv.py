"""Tests for json_csv.py."""

from pathlib import Path

import pytest

import json_csv

WorkDirs = tuple[Path, Path]


def test_writes_every_key_and_copies_values_as_written(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "rows.json").write_text(
        '[{"id": "007", "score": 1.50, "ok": true},'
        ' {"id": "042", "score": null, "tags": ["a"]}]',
        encoding="utf-8",
    )

    summary = json_csv.convert_json_to_csv(input_dir, output_dir)

    assert "rows.csv" in summary
    assert (output_dir / "rows.csv").read_text(encoding="utf-8") == (
        'id,score,ok,tags\n007,1.50,true,\n042,,,"[""a""]"\n'
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ('{"results": []}', "expected a list of objects"),
        ('[{"a": 1, "a": 2}]', "repeats a key"),
        ('[{"a": NaN}]', "NaN is not valid JSON"),
        ('[{"a": {"b": Infinity}}]', "Infinity is not valid JSON"),
    ],
)
def test_fails_without_writing_what_it_cannot_convert_whole(
    text: str, reason: str, work_dirs: WorkDirs
) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "bad.json").write_text(text, encoding="utf-8")

    summary = json_csv.convert_json_to_csv(input_dir, output_dir)

    assert reason in summary
    assert not (output_dir / "bad.csv").exists()
