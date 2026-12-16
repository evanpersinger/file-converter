"""Convert the tables in PDF files to TOON.

For each .pdf in input/, writes a .toon file to output/ holding the tables PyMuPDF finds.
Only ruled tables with at least two columns are found, and a PDF with none fails.
"""

import json
import sys
from pathlib import Path
from typing import NamedTuple, TypedDict

import fitz
import toon_format

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from external_tool import run_tool
from toon_tables import FoundTable, column_values, tables_to_data

# The tables are read in a process of their own, see pdf_tables_worker.py for why.
_WORKER = Path(__file__).resolve().with_name("pdf_tables_worker.py")

# Two tables on consecutive pages are one table that carries on when their left and right
# edges are within this many points of each other...
EDGE_TOLERANCE = 2.0
# ...and the first ends in the bottom, and the second starts in the top, this share of its page.
PAGE_BAND = 0.25


class _PageTable(TypedDict):
    bbox: list[float]  # left, top, right, bottom, in points
    rows: list[list[str | None]]


class _Page(TypedDict):
    height: float
    tables: list[_PageTable]


class _Placed(NamedTuple):
    """A table's cleaned rows, with where it sat on its page."""

    rows: list[list[str]]
    bbox: list[float]
    page_height: float


def _clean(cell: str | None) -> str:
    """A cell's text with its wrapped lines joined into one."""
    return ' '.join((cell or '').split())


def _read_page_tables(pdf_file) -> list[_Page]:
    """Every page's height and tables, with each table's rows of raw cell text and its box,
    read by the worker process.

    Raises:
        ValueError: If the worker could not read the PDF.
    """
    result = run_tool([sys.executable, str(_WORKER), str(pdf_file)])
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise ValueError(lines[-1] if lines else 'the tables could not be read')
    return json.loads(result.stdout)


def _starts_with_a_header(above: _Placed, below: _Placed) -> bool:
    """Whether `below`'s first row reads as a header: it would turn one of `above`'s typed
    columns (numbers, true/false) back into text."""
    # shortcut: when every column of `above` is text there is nothing to tell by, so it joins
    # on position alone; compare header-like rows if all-text tables get merged wrongly
    for column in range(len(above.rows[0])):
        body = [row[column] for row in above.rows[1:]]
        joined = [*body, below.rows[0][column]]
        if column_values(body) is not body and column_values(joined) is joined:
            return True
    return False


def _carries_on(above: _Placed, below: _Placed) -> bool:
    """Whether `below`, the first table on a page, is the rest of `above`, the last table on
    the page before, judging by where they sit: the same columns, lined up edge to edge, with
    `above` reaching the bottom of its page and `below` starting at the top of its own, and
    `below` not opening with a header row of its own."""
    return (
        len(above.rows[0]) == len(below.rows[0])
        and abs(above.bbox[0] - below.bbox[0]) <= EDGE_TOLERANCE
        and abs(above.bbox[2] - below.bbox[2]) <= EDGE_TOLERANCE
        and above.bbox[3] >= above.page_height * (1 - PAGE_BAND)
        and below.bbox[1] <= below.page_height * PAGE_BAND
        and not _starts_with_a_header(above, below)
    )


def _find_tables(pages: list[_Page]) -> list[FoundTable]:
    """The tables in a PDF, in reading order, with no titles.

    A table that carries on to the next page is joined back to the first. It shows up there
    as a second table, either with the header row repeated, or without it, in which case its
    position decides (see `_carries_on`).
    """
    found: list[list[list[str]]] = []
    carried_over = None  # the last table on the previous page, which may continue here
    for page in pages:
        last_on_page = None
        for index, table in enumerate(page["tables"]):
            rows = [[_clean(cell) for cell in row] for row in table["rows"]]
            placed = _Placed(rows, table["bbox"], page["height"])
            repeats_header = carried_over is not None and rows[0] == carried_over.rows[0]
            if index == 0 and carried_over is not None and (
                repeats_header or _carries_on(carried_over, placed)
            ):
                carried_over.rows.extend(rows[1:] if repeats_header else rows)
                last_on_page = _Placed(carried_over.rows, placed.bbox, placed.page_height)
            else:
                found.append(rows)
                last_on_page = placed
        carried_over = last_on_page
    return [FoundTable(None, rows) for rows in found]


# convert a pdf file to toon text
# handles conversion logic
def pdf_to_toon(pdf_file):
    """Read a PDF file and return its tables as TOON text

    Raises:
        ValueError: If the PDF is password protected or has no tables.
    """
    with fitz.open(pdf_file) as doc:
        if doc.needs_pass:
            raise ValueError('the PDF is password protected')
    found = _find_tables(_read_page_tables(pdf_file))
    if not found:
        raise ValueError(
            'no tables found (only tables drawn with ruling lines and at least two '
            'columns are found, and a scanned PDF has none)'
        )
    return toon_format.dumps(tables_to_data(found)) + '\n'


def _write_toon(source: Path, dest: Path) -> None:
    dest.write_text(pdf_to_toon(source), encoding='utf-8')


# convert all pdf files to toon files
# handles file system operations
def convert_pdf_to_toon(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert the tables in all PDF files in the input folder to TOON files in the output
    folder.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(
        input_dir, output_dir, ('.pdf',), ('.toon',), _write_toon, target_label="TOON"
    )


if __name__ == "__main__":
    result = convert_pdf_to_toon()
    if not result.startswith("Converted"):
        print(result)
