"""Convert Excel workbooks in input/ to Markdown tables in output/, one file per workbook."""

from pathlib import Path

import pandas as pd

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from csv_md import rows_to_markdown
from xlsx_csv import _trim_midnight


def xlsx_to_markdown(xlsx_file: str | Path) -> str:
    """Every sheet as a table. A workbook with several sheets gets a heading above each."""
    # dtype=str keeps 007 as 007, header=None keeps blank and repeated headers as written,
    # and keep_default_na=False stops pandas blanking cells that say NA, N/A or None.
    sheets = _trim_midnight(
        pd.read_excel(
            xlsx_file, sheet_name=None, header=None, dtype=str, keep_default_na=False
        )
    )

    parts = []
    for name, frame in sheets.items():
        table = rows_to_markdown(frame.fillna("").values.tolist())
        parts.append(f"## {name}\n\n{table}" if len(sheets) > 1 else table)
    return "\n".join(parts)


def _write_markdown(source: Path, dest: Path) -> None:
    dest.write_text(xlsx_to_markdown(source), encoding="utf-8")


def convert_xlsx_to_markdown(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all XLSX files in the input folder to Markdown files in the output folder.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(
        input_dir, output_dir, (".xlsx",), (".md",), _write_markdown, target_label="markdown"
    )


if __name__ == "__main__":
    result = convert_xlsx_to_markdown()
    if not result.startswith("Converted"):
        print(result)
