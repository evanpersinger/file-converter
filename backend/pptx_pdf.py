"""Convert PowerPoint (.pptx and the older .ppt) files to PDF.

For each .pptx or .ppt in input/, shells out to a headless LibreOffice (soffice) to render
the slides to PDF in output/. Requires LibreOffice to be installed.
"""

import shutil
import tempfile
from pathlib import Path

from batch_convert import INPUT_DIR, OUTPUT_DIR, convert_files
from external_tool import ToolTimeout, run_tool
from platform_tools import LIBREOFFICE_CANDIDATES, install_hint

LIBREOFFICE_NOT_FOUND = (
    f"LibreOffice not found. To install it: {install_hint('libreoffice')}"
)


def _find_libreoffice() -> str | None:
    """Resolve the LibreOffice executable across platforms, or None if there isn't one."""
    for candidate in LIBREOFFICE_CANDIDATES:
        try:
            check = run_tool([candidate, '--version'])
            if check.returncode == 0 or 'LibreOffice' in check.stdout:
                return candidate
        except (FileNotFoundError, ToolTimeout):
            continue
    return None


def convert_with_libreoffice(
    input_dir: str | Path,
    output_dir: str | Path,
    source_exts: tuple[str, ...],
    options: tuple[str, ...] = (),
    target: str = "pdf",
) -> str:
    """Convert every source_exts file in input_dir to a PDF with a headless LibreOffice.

    `options` are extra command line arguments, such as the reader to open the files with.
    `target` is what --convert-to is given, which can add settings for the PDF export.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    executable = None

    def find_executable() -> str | None:
        nonlocal executable
        executable = _find_libreoffice()
        if not executable:
            return LIBREOFFICE_NOT_FOUND
        print(f"Using LibreOffice executable: {executable}")
        return None

    # A throwaway profile per call, because two LibreOffice runs sharing the default one
    # collide and one of them fails.
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp, 'profile').as_uri()

        def render(source: Path, dest: Path) -> None:
            # LibreOffice names the PDF after the source, which is what dest is already called.
            # Some versions exit 0 without writing one, so it goes to tmp first, where a PDF
            # left in output/ by an earlier run can't pass for this one.
            rendered = Path(tmp, dest.name)
            result = run_tool(
                [executable, '--headless', f'-env:UserInstallation={profile}', *options,
                 '--convert-to', target, '--outdir', tmp, str(source)],
            )
            if result.returncode != 0 or not rendered.exists():
                raise RuntimeError(result.stderr.strip() or "LibreOffice could not open the file")
            shutil.move(rendered, dest)

        return convert_files(
            input_dir, output_dir, source_exts, ('.pdf',), render, precheck=find_executable
        )


def convert_pptx_to_pdf(
    input_dir: str | Path = INPUT_DIR, output_dir: str | Path = OUTPUT_DIR
) -> str:
    """Convert all PPTX and PPT files in the input folder to PDF files in the output folder.

    Requires LibreOffice to be installed.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    return convert_with_libreoffice(input_dir, output_dir, ('.pptx', '.ppt'))


if __name__ == "__main__":
    result = convert_pptx_to_pdf()
    if not result.startswith("Converted"):
        print(result)
