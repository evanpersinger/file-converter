"""Convert Markdown files in input/ to HTML pages in output/ via pandoc."""

from pathlib import Path
from shutil import which

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from external_tool import run_tool
from platform_tools import install_hint


def _run_pandoc(source: Path, dest: Path) -> None:
    result = run_tool(
        [
            "pandoc", str(source),
            "--sandbox",  # an upload can't make pandoc read other files or fetch addresses
            "--from=markdown",
            "--to=html5",
            "--standalone",  # a whole page, not a fragment
            "--mathml",  # the browser draws the math, so nothing loads from the internet
            f"--metadata=pagetitle:{source.stem}",
            "-o", str(dest),
        ]
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "unknown pandoc error")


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
        input_dir, output_dir, (".md",), (".html",), _run_pandoc, source_label="Markdown"
    )


if __name__ == "__main__":
    result = convert_markdown_to_html()
    if not result.startswith("Converted"):
        print(result)
