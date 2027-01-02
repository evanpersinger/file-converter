"""Convert Word (.docx) documents in input/ to plain text in output/ via pandoc."""

from pathlib import Path
from shutil import which

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from external_tool import run_tool
from platform_tools import install_hint


def _run_pandoc(source: Path, dest: Path) -> None:
    result = run_tool(
        [
            "pandoc", str(source),
            "--to=plain",
            "--wrap=none",  # no hard line breaks at 72 columns
            f"--lua-filter={Path(__file__).resolve().with_name('docx_titles.lua')}",
            "-o", str(dest),
        ]
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "unknown pandoc error")


def convert_docx_to_text(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all DOCX files in the input folder to text files in the output folder.

    Uses pandoc. Formatting, images and link URLs are dropped. Requires pandoc to be
    installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    if not which("pandoc"):
        return f"Error: pandoc not found. Install it with: {install_hint('pandoc')}"

    return convert_files(input_dir, output_dir, (".docx",), (".txt",), _run_pandoc)


if __name__ == "__main__":
    result = convert_docx_to_text()
    if not result.startswith("Converted"):
        print(result)
