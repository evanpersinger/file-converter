"""Convert plain-text (.txt) files to PDF.

For each .txt in input/ (or a file passed as an argument), builds a titled PDF with
reportlab, one paragraph per line. Writes to output/.
"""

import os
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

from batch_convert import INPUT_DIR, OUTPUT_DIR, read_text
from find_files import find_files

MAX_WARNED_CHARS = 20


def undrawable_chars(text: str) -> list[str]:
    """Distinct characters Courier can't draw, since it only covers Windows-1252."""
    missing = []
    for char in dict.fromkeys(text):
        try:
            char.encode('cp1252')
        except UnicodeEncodeError:
            missing.append(char)
    return missing


def warn_undrawable_chars(text: str) -> None:
    """Name the characters that won't survive a conversion to Courier."""
    missing = undrawable_chars(text)
    if missing:
        shown = ''.join(missing[:MAX_WARNED_CHARS])
        if len(missing) > MAX_WARNED_CHARS:
            shown += '...'
        print(f"Warning: {len(missing)} character(s) can't be drawn and will be blank or wrong "
              f"in the PDF: {shown}")


def source_line_markup(line: str) -> str:
    """Preserve indentation and aligned columns, leaving single spaces available for wrapping."""
    escaped = escape(line.expandtabs(4))
    return re.sub(r'^ +| {2,}', lambda m: '&nbsp;' * len(m.group()), escaped)


# Convert a .txt file to PDF
# returns True if successful, False otherwise
def convert_txt_to_pdf(
    txt_path: str,
    output_path: str | None = None,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
) -> bool:
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # if the provided path already points to a PDF let user know and return False
    if Path(txt_path).suffix.lower() == ".pdf":
        print("That file is already in pdf format")
        return False

    # Build full input path
    full_input_path = Path(txt_path) if os.path.isabs(str(txt_path)) else input_dir / txt_path
    if not full_input_path.exists():
        print(f"Error: Text file '{full_input_path}' not found")
        return False

    # Compute output name
    if output_path is None:
        pdf_name = f"{full_input_path.stem}.pdf"
    else:
        pdf_name = Path(output_path).name
    full_output_path = output_dir / pdf_name

    try:
        text_content = read_text(full_input_path, translate_newlines=True)
        warn_undrawable_chars(text_content)

        # Create PDF document
        doc = SimpleDocTemplate(str(full_output_path), pagesize=letter)
        styles = getSampleStyleSheet()

        # Create custom styles
        title_style = ParagraphStyle(
            'TextTitle',
            parent=styles['Title'],
            fontSize=16,
            spaceAfter=20,
            alignment=1  # Center alignment
        )

        # Monospace with no gap between lines, so indentation and aligned columns survive
        normal_style = ParagraphStyle(
            'TextStyle',
            parent=styles['Normal'],
            fontName='Courier',
            fontSize=9,
            leading=11,
            leftIndent=0,
            rightIndent=0,
            spaceAfter=0
        )

        # Build PDF content
        story = []

        # Add title
        filename = full_input_path.stem
        title = Paragraph(f"Text File: {escape(filename)}", title_style)
        story.append(title)
        story.append(Spacer(1, 20))

        # Add text content
        lines = text_content.split('\n')
        for line in lines:
            if line.strip():
                story.append(Paragraph(source_line_markup(line), normal_style))
            else:
                story.append(Spacer(1, 11))  # Empty line spacing, one line tall

        # Build PDF
        existed_before = full_output_path.exists()
        print(f"Converting {full_input_path.name} to pdf")
        doc.build(story)

        if full_output_path.exists():
            print(f"Converted {full_input_path.name} to {full_output_path.name}")
            if existed_before:
                print(f"Overwrote existing file: {full_output_path.name}")
            return True
        else:
            print("PDF creation failed")
            return False

    except Exception as e:
        print(f"Error creating PDF: {e}")
        return False


def main():
    if len(sys.argv) < 2:
        # No args: convert all .txt files in input/
        INPUT_DIR.mkdir(exist_ok=True)
        txt_files = [Path(p) for p in find_files(INPUT_DIR, ".txt")]
        if not txt_files:
            print("No .txt files found in input folder")
            print("Usage: python txt_pdf.py <file.txt> [output.pdf]")
            print("Example: python txt_pdf.py notes.txt")
            print("Example: python txt_pdf.py notes.txt my_notes.pdf")
            return
        any_failed = False
        for txt in txt_files:
            ok = convert_txt_to_pdf(txt.name, None)
            if not ok:
                any_failed = True
        if any_failed:
            sys.exit(1)
        return

    txt_file = sys.argv[1]
    output_file = sys.argv[2] if len(sys.argv) > 2 else None
    success = convert_txt_to_pdf(txt_file, output_file)
    if not success:
        sys.exit(1)


if __name__ == "__main__":
    main()
