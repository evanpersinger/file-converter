"""Convert CSV files in input/ to JSON in output/, one object per row."""

import csv
import io
import json
from pathlib import Path

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files, read_text
from toon_tables import FoundTable, tables_to_data


def csv_to_data(csv_file: str | Path) -> list[dict]:
    """The rows of a CSV file as a list of objects, keyed by the header row.

    Raises:
        ValueError: If a row has more values than there are headers.
    """
    # newline='' so quoted newlines inside a cell reach the reader untouched.
    reader = csv.reader(io.StringIO(read_text(csv_file), newline=""))
    rows: list[list[str]] = []
    for row in reader:
        if not row:  # a blank line
            continue
        # tables_to_data cuts a wide row down to the header, so it is refused here. Empty
        # extras (a trailing comma) hold nothing and are fine.
        if rows and any(row[len(rows[0]):]):
            raise ValueError(f"line {reader.line_num} has more values than there are headers")
        rows.append(row)

    return tables_to_data([FoundTable(None, rows)]) if rows else []


def _write_json(source: Path, dest: Path) -> None:
    text = json.dumps(csv_to_data(source), indent=2, ensure_ascii=False)
    dest.write_text(text + "\n", encoding="utf-8")


def convert_csv_to_json(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all CSV files in the input folder to JSON files in the output folder.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(input_dir, output_dir, (".csv",), (".json",), _write_json)


if __name__ == "__main__":
    result = convert_csv_to_json()
    if not result.startswith("Converted"):
        print(result)
