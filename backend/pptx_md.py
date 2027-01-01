"""Convert PowerPoint (.pptx and the older .ppt) files to Markdown.

For each .pptx or .ppt in input/, walks every slide with python-pptx, adds a `## Slide N`
heading, preserves slide titles and speaker notes, and writes the text to output/. A .ppt is
first saved as a .pptx by LibreOffice, since python-pptx can't read the old format.
"""

import re
import tempfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.shapes.group import GroupShape

import pptx_pdf
from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from external_tool import run_tool

# These start emphasis, code, links or raw HTML wherever they appear in a line
_INLINE_SPECIALS = re.compile(r'([\\`*\[\]<])')
# An underscore between two letters or digits is literal (snake_case, pptx_md.py). At a
# word edge it can start emphasis. [^\W_] is "a letter or digit".
_EDGE_UNDERSCORE = re.compile(r'(?<![^\W_])_|_(?![^\W_])')
# An ampersand only matters when it looks like an entity (&amp;, &#35;), otherwise R&D is literal
_ENTITY = re.compile(r'&(?=#?[A-Za-z0-9]+;)')


def _escape_inline(text):
    """Backslash-escape the characters that would otherwise be read as Markdown.

    Pass a whole paragraph, cell or heading rather than a single line: emphasis and
    strikethrough can run across a soft line break within a paragraph.
    """
    text = _ENTITY.sub(r'\\&', _INLINE_SPECIALS.sub(r'\\\1', text))
    # Strikethrough needs a pair of tildes, so a lone one (~5 minutes) stays as typed
    if text.count('~') > 1:
        text = text.replace('~', r'\~')
    return _EDGE_UNDERSCORE.sub(r'\\_', text)


def _escape_line_start(line):
    """Escape a marker that would turn the start of a line into a heading, quote or list."""
    line = re.sub(r'^(#{1,6}(?=\s|$)|>|[-+](?=[\s+-]|$))', r'\\\1', line)
    return re.sub(r'^(\d{1,9})([.)])(?=\s|$)', r'\1\\\2', line)


def _cell_text(cell):
    """Cell text on one line, escaped so Markdown characters and pipes stay literal."""
    if cell.is_spanned:
        return ""
    return _escape_inline(" ".join(cell.text.split())).replace("|", "\\|")


def _table_to_markdown(table):
    """Render a table as Markdown, treating the first row as the header.

    Markdown has no column span, so a cell covered by a merge comes out empty and
    the text stays in the cell the merge started from.
    """
    header, *body = [[_cell_text(cell) for cell in row.cells] for row in table.rows]
    lines = ['| ' + ' | '.join(header) + ' |',
             '| ' + ' | '.join(['---'] * len(header)) + ' |']
    lines += ['| ' + ' | '.join(row) + ' |' for row in body]
    return '\n'.join(lines)


def _list_marker(paragraph, body):
    """Use explicit bullet settings first, then the content placeholder's default."""
    # python-pptx exposes the level but not the bullet type.
    props = paragraph._p
    if props.xpath("./a:pPr/a:buNone"):
        return ""
    if props.xpath("./a:pPr/a:buAutoNum"):
        return "1. "
    if body or props.xpath("./a:pPr/a:buChar | ./a:pPr/a:buBlip"):
        return "- "
    return ""


def _paragraphs_to_markdown(frame, *, body=False):
    """Keep paragraphs separated and consecutive list items on their own lines.

    python-pptx returns a soft line break (Shift+Enter) as a raw vertical tab, so it
    becomes a Markdown hard break (a backslash at the end of the line) instead. Inline
    characters are escaped across the whole paragraph, but a line marker is escaped per
    line, since a line after a break can start with one too.
    """
    paragraphs = []
    in_list = False
    for paragraph in frame.paragraphs:
        lines = [_escape_line_start(line.strip())
                 for line in _escape_inline(paragraph.text).split("\v") if line.strip()]
        if not lines:
            continue
        marker = _list_marker(paragraph, body)
        if paragraphs and not (marker and in_list):
            paragraphs.append("")
        prefix = "  " * paragraph.level + marker if marker else ""
        paragraphs.append(prefix + ("\\\n" + " " * len(prefix)).join(lines))
        in_list = bool(marker)
    return "\n".join(paragraphs)


def _is_heading(shape, title_id, body):
    paragraphs = shape.text_frame.paragraphs
    if len(paragraphs) != 1:
        return False
    if title_id is not None:
        return shape.shape_id == title_id
    # Without a slide title, keep the old font heuristic for short single lines.
    if "\v" in shape.text or len(shape.text.strip()) > 100 or _list_marker(paragraphs[0], body):
        return False
    runs = paragraphs[0].runs
    return bool(runs and runs[0].font.size and runs[0].font.size > 200000)


def _append_shape_text(shape, markdown_content, title_id):
    """Append one shape's text to markdown_content, recursing into groups.

    Every block ends with a blank line, so neighbouring shapes stay separate
    paragraphs and a table is never glued to the text around it.
    """
    if isinstance(shape, GroupShape):
        for child in shape.shapes:
            _append_shape_text(child, markdown_content, title_id)
        return

    if shape.has_table:
        markdown_content.append(f"{_table_to_markdown(shape.table)}\n\n")
        return

    if shape.has_text_frame and shape.text.strip():
        body = shape.is_placeholder and shape.placeholder_format.type in (
            PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT
        )
        if _is_heading(shape, title_id, body):
            heading = _escape_inline(' '.join(shape.text.split()))
            # A trailing run of #s would be read as the heading's closing sequence
            heading = re.sub(r'(?<![^\s])(#+)$', r'\\\1', heading)
            markdown_content.append(f"### {heading}\n\n")
            return

        markdown_content.append(f"{_paragraphs_to_markdown(shape.text_frame, body=body)}\n\n")


def extract_text_from_pptx(pptx_file):
    """Extract text from PowerPoint file and format as markdown"""
    prs = Presentation(pptx_file)
    markdown_content = []

    for slide_num, slide in enumerate(prs.slides, start=1):
        markdown_content.append(f"## Slide {slide_num}\n")

        title = slide.shapes.title
        title_id = title.shape_id if title is not None and title.text.strip() else None
        for shape in slide.shapes:
            _append_shape_text(shape, markdown_content, title_id)

        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None and notes.text.strip():
                markdown_content.append(f"### Notes\n\n{_paragraphs_to_markdown(notes)}\n\n")

        markdown_content.append("---\n\n")

    return ''.join(markdown_content)


def _ppt_to_pptx(source: Path, outdir: Path) -> Path:
    """Have headless LibreOffice save an old .ppt as a .pptx in `outdir`, and return its path."""
    executable = pptx_pdf._find_libreoffice()
    if not executable:
        raise RuntimeError(pptx_pdf.LIBREOFFICE_NOT_FOUND)

    # A throwaway profile per call, because two LibreOffice runs sharing the default one
    # collide and one of them fails.
    with tempfile.TemporaryDirectory() as profile_dir:
        result = run_tool(
            [executable, '--headless', f'-env:UserInstallation={Path(profile_dir).as_uri()}',
             '--convert-to', 'pptx', '--outdir', str(outdir), str(source)],
        )
    converted = outdir / f"{source.stem}.pptx"
    if result.returncode != 0 or not converted.exists():
        raise RuntimeError(result.stderr.strip() or "LibreOffice could not open the file")
    return converted


def _write_markdown(source: Path, dest: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        if source.suffix.lower() == '.ppt':
            source = _ppt_to_pptx(source, Path(tmp))
        # Extract text and format as markdown
        dest.write_text(extract_text_from_pptx(str(source)), encoding='utf-8')


def convert_pptx_to_markdown(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all PPTX and PPT files in the input folder to Markdown files in the output folder.

    A .ppt needs LibreOffice installed, a .pptx does not.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_files(
        input_dir, output_dir, ('.pptx', '.ppt'), ('.md',), _write_markdown, target_label="markdown"
    )


if __name__ == "__main__":
    result = convert_pptx_to_markdown()
    if not result.startswith("Converted"):
        print(result)
