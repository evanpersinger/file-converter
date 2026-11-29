"""Convert Markdown files in input/ to Word (.docx) documents in output/ via pandoc."""

import tempfile
from pathlib import Path
from shutil import which

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from md_html import run_pandoc
from platform_tools import install_hint

# pandoc packs whatever picture the Markdown names into the document, so without this an
# upload could carry off any image on the machine, or make pandoc fetch a web address. Only
# paths that stay in the Markdown's folder are kept, plus data: pictures, which are inside
# the Markdown itself. A path is percent-decoded first, as pandoc does before opening it.
_PICTURE_GUARD = r"""
function Image(image)
  if image.src:match('^data:') then return nil end
  local path = image.src:gsub('%%(%x%x)', function(hex)
    return string.char(tonumber(hex, 16))
  end)
  if path:match('^[/\\]') or path:match(':') then return image.caption end
  for part in path:gmatch('[^/\\]+') do
    if part == '..' then return image.caption end
  end
end
"""


def _write_docx(source: Path, dest: Path) -> None:
    with tempfile.TemporaryDirectory() as work_dir:
        guard = Path(work_dir) / "picture_guard.lua"
        guard.write_text(_PICTURE_GUARD, encoding="utf-8")
        run_pandoc(
            source,
            dest,
            "--from=markdown",
            "--to=docx",
            f"--lua-filter={guard}",
            sandbox=False,  # it would block the Markdown's own pictures, the filter limits them
            # Run from the Markdown's folder, or a relative path is also looked up wherever
            # the server was started, and could pack one of its files.
            cwd=source.parent,
        )


def convert_markdown_to_docx(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all Markdown files in the input folder to DOCX files in the output folder.

    Uses pandoc, so math becomes Word equations. Pictures are packed in only from the
    Markdown file's own folder. Requires pandoc to be installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    if not which("pandoc"):
        return f"Error: pandoc not found. Install it with: {install_hint('pandoc')}"

    return convert_files(
        input_dir, output_dir, (".md",), (".docx",), _write_docx, source_label="Markdown"
    )


if __name__ == "__main__":
    result = convert_markdown_to_docx()
    if not result.startswith("Converted"):
        print(result)
