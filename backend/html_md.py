"""Convert HTML files in input/ to GitHub-style Markdown in output/ via pandoc."""

from pathlib import Path
from shutil import which

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from md_html import run_pandoc
from platform_tools import install_hint


def _write_markdown(source: Path, dest: Path) -> None:
    run_pandoc(
        source,
        dest,
        # Without native divs and spans, wrappers vanish and their text stays. A table that
        # Markdown can't draw is still kept, as HTML, where gfm-raw_html would drop it.
        "--from=html-native_divs-native_spans",
        "--to=gfm",
        "--wrap=none",  # no hard line breaks at 72 columns
    )


def convert_html_to_markdown(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all HTML files in the input folder to Markdown files in the output folder.

    Uses pandoc. Styling is dropped and images stay as links. Requires pandoc to be
    installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    if not which("pandoc"):
        return f"Error: pandoc not found. Install it with: {install_hint('pandoc')}"

    return convert_files(
        input_dir,
        output_dir,
        (".html", ".htm"),
        (".md",),
        _write_markdown,
        target_label="markdown",
    )


if __name__ == "__main__":
    result = convert_html_to_markdown()
    if not result.startswith("Converted"):
        print(result)
