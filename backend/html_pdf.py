"""Convert HTML files in input/ (or one passed as an argument) to PDF in output/.

Headless Chrome prints each file, so CSS and layout are kept. Linked CSS and images are
found only if they sit next to the HTML.
"""


import os
import shutil
import sys
import tempfile
from pathlib import Path

import html_svg
from batch_convert import INPUT_DIR, OUTPUT_DIR


def convert_html_to_pdf(
    html_path: str,
    output_path: str | None = None,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
) -> bool:
    """
    Convert an .html file to PDF.

    Args:
        html_path (str | Path): Path to the .html file (relative to input folder or absolute)
        output_path (str | Path | None): Desired output PDF filename. If None, uses input stem + .pdf

    Returns:
        bool: True if conversion successful, False otherwise
    """
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Early guard: if the provided path already points to a PDF, bail out
    if Path(html_path).suffix.lower() == ".pdf":
        print("That file is already in pdf format")
        return False

    # Build full input path
    full_input_path = Path(html_path) if os.path.isabs(str(html_path)) else input_dir / html_path
    if not full_input_path.exists():
        print(f"Error: HTML file '{full_input_path}' not found")
        return False

    # Compute output name
    if output_path is None:
        pdf_name = f"{full_input_path.stem}.pdf"
    else:
        pdf_name = Path(output_path).name
    full_output_path = output_dir / pdf_name

    existed_before = full_output_path.exists()

    missing = html_svg.chrome_missing()
    if missing:
        print(missing)
        return False

    try:
        print(f"Converting {full_input_path.name} to pdf")
        # Printed to a temp folder first, so a stale PDF from an earlier run cannot
        # make a failed Chrome run look like it worked.
        with tempfile.TemporaryDirectory() as work_dir:
            printed_file = os.path.join(work_dir, "page.pdf")
            profile_dir = os.path.join(work_dir, "profile")
            html_svg._print_to_pdf(str(full_input_path), printed_file, profile_dir)
            shutil.copyfile(printed_file, full_output_path)
    except Exception as e:
        print(f"Error converting {full_input_path.name}: {e}")
        return False

    print(f"Converted {full_input_path.name} to {full_output_path.name}")
    if existed_before:
        print(f"Overwrote existing file: {full_output_path.name}")
    return True


def main():
    if len(sys.argv) < 2:
        # No args: convert all .html/.htm files in input/ (recursively)
        input_dir = INPUT_DIR
        input_dir.mkdir(exist_ok=True)
        html_files = sorted(
            p for p in input_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in {".html", ".htm"}
        )
        if not html_files:
            print(f"No .html files found in input folder: {input_dir}")
            print("Drop your HTML files into the 'input' folder and re-run.")
            return
        any_failed = False
        for html in html_files:
            ok = convert_html_to_pdf(html.name, None)
            if not ok:
                any_failed = True
        if any_failed:
            sys.exit(1)
        return

    html_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    success = convert_html_to_pdf(html_file, output_file)
    if not success:
        sys.exit(1)


if __name__ == "__main__":
    main()




