"""Convert Markdown files in input/ to HTML pages in output/ via pandoc."""

import tempfile
from pathlib import Path
from shutil import which

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files, read_text
from external_tool import run_tool
from platform_tools import install_hint


def run_pandoc(
    source: Path, dest: Path, *flags: str, sandbox: bool = True, cwd: Path | None = None
) -> None:
    """Run pandoc on a text file, shared with html_md and md_docx.

    The sandbox stops an upload making pandoc read other files or fetch addresses. A caller
    that turns it off has to limit that some other way. cwd is where pandoc runs, which is
    where it looks up a relative path.

    Raises:
        RuntimeError: If pandoc fails.
    """
    with tempfile.TemporaryDirectory() as work_dir:
        # pandoc reads a Windows-1252 file as Latin-1, which turns curly quotes into
        # invisible characters, so it is handed a UTF-8 copy.
        utf8_copy = Path(work_dir) / "source"
        utf8_copy.write_text(read_text(source), encoding="utf-8")
        guard = ["--sandbox"] if sandbox else []
        command = ["pandoc", str(utf8_copy), *guard, *flags, "-o", str(dest.resolve())]
        result = run_tool(command, cwd=cwd)

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "unknown pandoc error")


def _write_html(source: Path, dest: Path) -> None:
    run_pandoc(
        source,
        dest,
        "--from=markdown",
        "--to=html5",
        "--standalone",  # a whole page, not a fragment
        "--mathml",  # the browser draws the math, so nothing loads from the internet
        f"--metadata=pagetitle:{source.stem}",
    )


def convert_markdown_to_html(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all Markdown files in the input folder to HTML files in the output folder.

    Uses pandoc. Images stay as links, they are not packed into the page. Requires pandoc
    to be installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    if not which("pandoc"):
        return f"Error: pandoc not found. Install it with: {install_hint('pandoc')}"

    return convert_files(
        input_dir, output_dir, (".md",), (".html",), _write_html, source_label="Markdown"
    )


if __name__ == "__main__":
    result = convert_markdown_to_html()
    if not result.startswith("Converted"):
        print(result)
