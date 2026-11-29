"""Tests for md_docx.py. These run the real pandoc, so they need it installed."""

import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

import md_docx

WorkDirs = tuple[Path, Path]


def _packed_pictures(docx_path: Path) -> list[str]:
    with zipfile.ZipFile(docx_path) as archive:
        return [name for name in archive.namelist() if name.startswith("word/media/")]


def test_packs_the_pictures_beside_the_markdown_and_writes_word_math(
    work_dirs: WorkDirs, write_image: Callable[..., Path]
) -> None:
    input_dir, output_dir = work_dirs
    write_image(input_dir / "my plot.png", "PNG")
    (input_dir / "notes.md").write_text(
        "# Heading\n\n$x^2$\n\n![plot](my%20plot.png)\n", encoding="utf-8"
    )

    summary = md_docx.convert_markdown_to_docx(input_dir, output_dir)

    assert "notes.docx" in summary
    assert len(_packed_pictures(output_dir / "notes.docx")) == 1
    with zipfile.ZipFile(output_dir / "notes.docx") as archive:
        assert b"<m:oMath" in archive.read("word/document.xml")


@pytest.mark.parametrize(
    "link",
    [
        "{outside}",
        "../outside.png",
        "..%2Foutside.png",
        "file://{outside}",
        # Relative to the folder the tests run from, which pandoc must not search
        "backend/tests/outside.png",
    ],
)
def test_leaves_out_a_picture_from_anywhere_else(
    link: str,
    work_dirs: WorkDirs,
    write_image: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_dir, output_dir = work_dirs
    outside = write_image(tmp_path / "outside.png", "PNG")
    # Stands in for the folder the server was started from
    (tmp_path / "backend" / "tests").mkdir(parents=True)
    write_image(tmp_path / "backend" / "tests" / "outside.png", "PNG")
    monkeypatch.chdir(tmp_path)
    (input_dir / "notes.md").write_text(
        f"![secret]({link.format(outside=outside)})\n", encoding="utf-8"
    )

    md_docx.convert_markdown_to_docx(input_dir, output_dir)

    assert _packed_pictures(output_dir / "notes.docx") == []
