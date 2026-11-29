"""Convert Excel workbooks (.xlsx) in input/ to PDF in output/, one page per sheet.

A headless LibreOffice renders them.
"""

from pathlib import Path

from batch_convert import INPUT_DIR, OUTPUT_DIR
from pptx_pdf import convert_with_libreoffice

# Without a named reader, LibreOffice opens a junk file called .xlsx as plain text and
# "converts" it into a PDF of garbage.
EXCEL_READER = "--infilter=Calc MS Excel 2007 XML"

# Each sheet becomes one page as big as it needs, so no column or row is cut off onto
# another page.
ONE_PAGE_PER_SHEET = (
    'pdf:calc_pdf_Export:{"SinglePageSheets":{"type":"boolean","value":"true"}}'
)


def convert_xlsx_to_pdf(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all XLSX files in the input folder to PDF files in the output folder.

    Requires LibreOffice to be installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_with_libreoffice(
        input_dir, output_dir, (".xlsx",), (EXCEL_READER,), ONE_PAGE_PER_SHEET
    )


if __name__ == "__main__":
    result = convert_xlsx_to_pdf()
    if not result.startswith("Converted"):
        print(result)
