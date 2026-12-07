"""Combine the files in input/ into one file in output/.

Images and PDFs merge into a single PDF, text files are concatenated. Natural sort order.
"""

import csv
import io
import json
import os
import sys
import re
import shutil
import tempfile
import uuid
from pathlib import Path

import pillow_heif
import toon_format
from PIL import Image
from pypdf import PdfReader, PdfWriter

from batch_convert import INPUT_DIR, OUTPUT_DIR, read_text
from docx_pdf import convert_docx_to_pdf
from image_convert import eight_bit, upright
from pptx_pdf import convert_pptx_to_pdf
from xlsx_pdf import convert_xlsx_to_pdf

pillow_heif.register_heif_opener()

# Every extension Pillow can open, read once the HEIC opener is registered so .heic counts.
IMAGE_EXTS = {ext for ext, fmt in Image.registered_extensions().items() if fmt in Image.OPEN}

# Formats that stay valid when joined as text. csv, json, toon and ipynb would come out
# broken that way, so they have their own joins.
TEXT_EXTS = {'.txt', '.md', '.sql', '.r', '.rmd', '.html', '.htm'}

# Office files have no simple merge, so each is rendered to PDF and the PDFs are merged.
OFFICE_TO_PDF = {
    '.docx': convert_docx_to_pdf,
    '.xlsx': convert_xlsx_to_pdf,
    '.pptx': convert_pptx_to_pdf,
    '.ppt': convert_pptx_to_pdf,
}

# A combined HEIC is written as JPG, which every viewer opens. Office files come out as PDF.
COMBINED_SUFFIX = {'.heic': '.jpg', '.heif': '.jpg', **dict.fromkeys(OFFICE_TO_PDF, '.pdf')}


def natural_sort_key(path):
    """Extract numbers from filename for natural sorting (Q1, Q2, Q10 instead of Q1, Q10, Q2)"""
    return [int(text) if text.isdigit() else text.lower()
            for text in re.split(r'(\d+)', str(path.name))]


# Different spellings of one format, so combining IMG_1.jpg with IMG_2.jpeg is not
# rejected as a mix on a technicality.
SUFFIX_ALIASES = {'.jpeg': '.jpg', '.tif': '.tiff', '.htm': '.html'}


def canonical_suffix(path: Path) -> str:
    """Lowercased extension, with alternate spellings folded onto one name."""
    suffix = path.suffix.lower()
    return SUFFIX_ALIASES.get(suffix, suffix)


def get_file_type(file_path: Path) -> str:
    """Detect file type from extension."""
    ext = file_path.suffix.lower()
    if ext == '.pdf':
        return 'pdf'
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in TEXT_EXTS:
        return 'text'
    if ext in ('.csv', '.json', '.toon', '.ipynb'):
        return ext[1:]
    if ext in OFFICE_TO_PDF:
        return 'office'
    return 'unsupported'


def _resolve_inputs(file_paths: list[str], input_dir: Path) -> list[Path]:
    """Full paths for the files that exist. A relative name is looked up in input_dir,
    with an 'input/' prefix dropped if the caller included it."""
    found = []
    for file_path in map(str, file_paths):
        if os.path.isabs(file_path):
            full_path = Path(file_path)
        else:
            full_path = input_dir / re.sub(r'^input[/\\]', '', file_path)
        if not full_path.exists():
            print(f"Warning: File '{full_path}' not found in input folder, skipping")
            continue
        found.append(full_path)
    return found


def _stack_images(paths: list[Path], output_path: Path) -> None:
    """Stack the images top to bottom, each centred, transparent areas left white."""
    # Open each image only long enough to read it: a loaded copy (EXIF
    # orientation applied, alpha kept as a mask) is kept, the file is closed.
    images = []
    for img_path in paths:
        with Image.open(img_path) as opened:
            img = eight_bit(upright(opened))
            img = img.convert('RGBA') if 'A' in img.getbands() or 'transparency' in img.info else img.convert('RGB')
        images.append(img)
    max_width = max(img.width for img in images)
    combined = Image.new('RGB', (max_width, sum(img.height for img in images)), color='white')

    y_offset = 0
    for img in images:
        mask = img.getchannel('A') if img.mode == 'RGBA' else None
        combined.paste(img.convert('RGB'), ((max_width - img.width) // 2, y_offset), mask)
        y_offset += img.height
    combined.save(output_path)


def _merge_pdfs(paths: list[Path], output_path: Path) -> None:
    writer = PdfWriter()
    for pdf_path in paths:
        for page in PdfReader(pdf_path).pages:
            writer.add_page(page)
    with open(output_path, 'wb') as outfile:
        writer.write(outfile)


def _join_text(paths: list[Path], output_path: Path) -> None:
    """Write the files one after another, a header with the file name between each."""
    with open(output_path, 'w', encoding='utf-8') as outfile:
        for i, input_path in enumerate(paths):
            if i > 0:
                outfile.write("\n" + "=" * 80 + "\n")
                outfile.write(f"File: {input_path.name}\n")
                outfile.write("=" * 80 + "\n\n")
            # A file that cannot be read (UTF-16 included) raises out to combine_files, so it
            # is reported as a failure instead of being left out of a "successful" result.
            content = read_text(input_path, translate_newlines=True)
            outfile.write(content)
            if content and not content.endswith('\n'):
                outfile.write('\n')


def _merge_office(paths: list[Path], output_path: Path) -> None:
    """Render each office file to PDF with LibreOffice, then merge the PDFs in order."""
    convert = OFFICE_TO_PDF[paths[0].suffix.lower()]
    with tempfile.TemporaryDirectory() as tmp:
        # Only the chosen files are copied in, since the converter takes a whole folder
        render_in, render_out = Path(tmp) / 'in', Path(tmp) / 'out'
        render_in.mkdir()
        for path in paths:
            shutil.copy(path, render_in / path.name)
        summary = convert(render_in, render_out)
        pdfs = [render_out / f"{path.stem}.pdf" for path in paths]
        if not all(pdf.exists() for pdf in pdfs):
            raise ValueError(summary)
        _merge_pdfs(pdfs, output_path)


def _join_csv(paths: list[Path], output_path: Path) -> None:
    """One header row, then every file's rows in order. Every header must match the first."""
    header: list[str] | None = None
    rows: list[list[str]] = []
    for path in paths:
        # newline='' so quoted newlines inside a cell reach the reader untouched
        file_rows = [row for row in csv.reader(io.StringIO(read_text(path), newline='')) if row]
        if not file_rows:
            raise ValueError(f"{path.name} is empty")
        if header is None:
            header = file_rows[0]
        elif file_rows[0] != header:
            raise ValueError(f"{path.name} has different columns than {paths[0].name}")
        rows.extend(file_rows[1:])

    with open(output_path, 'w', encoding='utf-8', newline='') as outfile:
        writer = csv.writer(outfile)
        writer.writerow(header)
        writer.writerows(rows)


def _join_documents(paths: list[Path], output_path: Path, loads, dumps, label: str) -> None:
    """Each file's contents become one entry of an outer list, in order."""
    documents = []
    for path in paths:
        try:
            documents.append(loads(read_text(path)))
        except ValueError as e:
            raise ValueError(f"{path.name} is not valid {label}: {e}") from None
    output_path.write_text(dumps(documents) + '\n', encoding='utf-8')


def _join_json(paths: list[Path], output_path: Path) -> None:
    _join_documents(paths, output_path, json.loads,
                    lambda data: json.dumps(data, indent=2, ensure_ascii=False), 'JSON')


def _join_toon(paths: list[Path], output_path: Path) -> None:
    _join_documents(paths, output_path, toon_format.loads, toon_format.dumps, 'TOON')


def _join_notebooks(paths: list[Path], output_path: Path) -> None:
    """One notebook with every notebook's cells in order. Kernel and metadata come from
    the first."""
    combined = None
    seen_ids = set()
    for path in paths:
        try:
            notebook = json.loads(read_text(path))
        except ValueError as e:
            raise ValueError(f"{path.name} is not valid JSON: {e}") from None
        if not isinstance(notebook, dict) or not isinstance(notebook.get('cells'), list):
            raise ValueError(f"{path.name} is not a Jupyter notebook (v4)")
        for cell in notebook['cells']:
            # Cell ids must be unique, and combining a notebook with a copy of itself repeats them
            if 'id' in cell:
                while cell['id'] in seen_ids:
                    cell['id'] = uuid.uuid4().hex[:8]
                seen_ids.add(cell['id'])
        if combined is None:
            combined = notebook
        else:
            combined['cells'].extend(notebook['cells'])
    output_path.write_text(json.dumps(combined, indent=1, ensure_ascii=False) + '\n',
                           encoding='utf-8')


def combine_files(
    file_paths: list[str],
    output_path: str | None = None,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
) -> bool:
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if not file_paths:
        print("Error: No files specified to combine")
        return False

    input_paths = _resolve_inputs(file_paths, input_dir)
    if not input_paths:
        print("Error: No valid files found to combine")
        return False

    # Mixing formats used to write junk and report success: a .pdf among .txt files
    # landed in the text branch and its raw bytes went straight into the output. The
    # order of the list is left alone, files combine in the order they were passed.
    extensions = sorted({canonical_suffix(path) for path in input_paths})
    if len(extensions) > 1:
        print("Error: All files must have the same extension, got: "
              f"{', '.join(extensions)}")
        return False

    # Every input shares one extension, so the first file's type is all of theirs.
    first_file = input_paths[0]
    input_type = get_file_type(first_file)
    if input_type == 'unsupported':
        print(f"Error: Can't combine {first_file.suffix.lower() or 'extensionless'} files yet")
        return False
    if output_path is None:
        # The name comes from the first file (report.pdf -> report_combined.pdf), so
        # combining a second set of files doesn't produce the same name and replace the
        # first result in the UI's download list.
        suffix = first_file.suffix.lower()
        output_name = f"{first_file.stem}_combined{COMBINED_SUFFIX.get(suffix, suffix)}"
        output_type = input_type
    else:
        output_name = Path(output_path).name
        output_type = get_file_type(Path(output_name))

    if output_type == 'unsupported':
        print(f"Error: Can't write a combined {Path(output_name).suffix.lower()} file")
        return False
    if output_type == 'image' and input_type != 'image':
        print("Error: Cannot create image output from non-image files")
        return False
    if output_type == 'pdf' and input_type != 'pdf':
        print("Error: Cannot create PDF output from non-PDF files")
        return False

    full_output_path = output_dir / output_name
    existed_before = full_output_path.exists()
    writers = {'image': _stack_images, 'pdf': _merge_pdfs, 'csv': _join_csv,
               'json': _join_json, 'toon': _join_toon, 'ipynb': _join_notebooks,
               'office': _merge_office}
    write = writers.get(output_type, _join_text)
    try:
        write(input_paths, full_output_path)
    except Exception as e:
        print(f"Error combining files: {e}")
        return False

    if not full_output_path.exists():
        print("Error: Output file was not created")
        return False
    print(f"Successfully combined {len(input_paths)} file(s) into '{full_output_path}'")
    if existed_before:
        print(f"Overwrote existing file: {full_output_path.name}")
    return True


def main():
    input_dir = INPUT_DIR
    input_dir.mkdir(exist_ok=True)
    
    if len(sys.argv) < 2:
        # No args: combine all files in input/ folder (skip .DS_Store and other hidden files)
        all_files = sorted([f for f in input_dir.iterdir() if f.is_file() and not f.name.startswith('.')], 
                          key=natural_sort_key)
        if not all_files:
            print("No files found in input folder")
            print("Usage: python combine_files.py [file1] [file2] ... [output_file]")
            print("Example: python combine_files.py")
            print("         (combines all files in input/ folder - auto-detects output format)")
            print("Example: python combine_files.py file1.jpg file2.jpg")
            print("         (combines images into file1_combined.jpg)")
            print("Example: python combine_files.py file1.pdf file2.pdf")
            print("         (combines PDFs into file1_combined.pdf)")
            print("Example: python combine_files.py file1.txt file2.txt combined.txt")
            print("         (combines files with custom output name)")
            print("\nNote: Files are read from 'input/' folder and output is saved to 'output/' folder")
            print("      Output format matches input format (JPG→JPG, PDF→PDF, etc.)")
            return
        
        # Use all files, sorted alphabetically
        file_paths = [f.name for f in all_files]
        output_file = None
        print(f"Combining {len(file_paths)} file(s) from input folder...")
    else:
        # Has args: parse them
        args = sys.argv[1:]
        
        # If last arg looks like an output filename (has extension and no path separators),
        # treat it as output, otherwise all are input files
        if len(args) > 1:
            last_arg = args[-1]
            # Check if last arg looks like an output filename (has extension, no directory)
            if '.' in last_arg and '/' not in last_arg and '\\' not in last_arg:
                output_file = last_arg
                input_files = args[:-1]
            else:
                output_file = None
                input_files = args
        else:
            output_file = None
            input_files = args
        
        file_paths = input_files
    
    success = combine_files(file_paths, output_file)
    if not success:
        sys.exit(1)


if __name__ == "__main__":
    main()
