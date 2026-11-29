"""Convert JSON files in input/ (a list of objects) to CSV in output/, one row per object."""

import csv
import json
from pathlib import Path

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files, read_text


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    # json.loads keeps only the last of a repeated key, which would drop a value silently.
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("an object repeats a key, so one of its values would be lost")
    return data


def _cell(value: object, as_written: object) -> object:
    """What goes in one CSV cell. as_written is the same value with numbers left as text."""
    if value is None:
        return ""
    # true/false and nested data are written as JSON
    if isinstance(value, (bool, dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return as_written


def _write_csv(source: Path, dest: Path) -> None:
    text = read_text(source)
    rows = json.loads(text, object_pairs_hook=_unique_keys)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected a list of objects")
    # Read a second time so 1.50 is copied as 1.50, not rewritten as 1.5.
    written = json.loads(text, parse_float=str, parse_int=str, parse_constant=str)
    headers = list(dict.fromkeys(key for row in rows for key in row))

    with open(dest, "w", encoding="utf-8", newline="") as file:
        if not headers:
            return
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(headers)
        for row, raw in zip(rows, written):
            writer.writerow([_cell(row.get(key), raw.get(key)) for key in headers])


def convert_json_to_csv(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all JSON files in the input folder to CSV files in the output folder.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(input_dir, output_dir, (".json",), (".csv",), _write_csv)


if __name__ == "__main__":
    result = convert_json_to_csv()
    if not result.startswith("Converted"):
        print(result)
