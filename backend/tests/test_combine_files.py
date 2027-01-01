"""Tests for combine_files.py.

Three things are worth pinning here. The classification helpers, since every later
decision hangs off them. The rejection paths, because the module's own comment records
that mixing formats once wrote junk and reported success. And the alias table, which
the frontend keeps a hand-maintained copy of.
"""

import csv
import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import fitz
import pytest
import toon_format
from docx import Document
from PIL import Image

import combine_files
import pptx_pdf
from combine_files import (
    SUFFIX_ALIASES,
    canonical_suffix,
    get_file_type,
    natural_sort_key,
)

WorkDirs = tuple[Path, Path]

APP_TSX = Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.tsx"


def combine(work_dirs: WorkDirs, names: list[str]) -> bool:
    """combine_files.combine_files over the test's own input and output folders."""
    input_dir, output_dir = work_dirs
    return combine_files.combine_files(names, input_dir=input_dir, output_dir=output_dir)


# Classification helpers


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("photo.jpeg", ".jpg"),
        ("photo.JPEG", ".jpg"),
        ("scan.tif", ".tiff"),
        ("page.htm", ".html"),
        ("photo.png", ".png"),
        ("photo.PNG", ".png"),
        ("notes.txt", ".txt"),
    ],
)
def test_alternate_spellings_fold_onto_one_suffix(filename: str, expected: str) -> None:
    """IMG_1.jpg and IMG_2.jpeg are the same format, so combining them must not be
    rejected as a mix on a technicality."""
    assert canonical_suffix(Path(filename)) == expected


def test_files_sort_numerically_not_lexically() -> None:
    """Lexically Q10 sorts before Q2, which silently reorders a combined document."""
    names = [Path("Q1.txt"), Path("Q10.txt"), Path("Q2.txt")]
    assert [p.name for p in sorted(names, key=natural_sort_key)] == [
        "Q1.txt",
        "Q2.txt",
        "Q10.txt",
    ]


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("a.jpg", "image"),
        ("a.jpeg", "image"),
        ("a.png", "image"),
        ("a.gif", "image"),
        ("a.bmp", "image"),
        ("a.tiff", "image"),
        ("a.webp", "image"),
        ("a.heic", "image"),
        ("a.HEIC", "image"),
        ("a.pdf", "pdf"),
        ("a.PDF", "pdf"),
        ("a.txt", "text"),
        ("a.md", "text"),
        ("a.csv", "csv"),
        ("a.CSV", "csv"),
        ("a.json", "json"),
        ("a.toon", "toon"),
        ("a.ipynb", "ipynb"),
        ("a.docx", "office"),
        ("a.xlsx", "office"),
        ("a.pptx", "office"),
        ("a.ppt", "office"),
    ],
)
def test_file_type_is_detected_from_the_extension(filename: str, expected: str) -> None:
    assert get_file_type(Path(filename)) == expected


@pytest.mark.parametrize(
    "filename", ["logo.svg", "clip.mp4", "README"]
)
def test_formats_that_would_come_out_broken_are_unsupported(filename: str) -> None:
    """Joined as text these are binary junk or invalid csv/json/xml, so they are
    refused instead of written."""
    assert get_file_type(Path(filename)) == "unsupported"


# The alias table the frontend duplicates


def test_the_frontend_alias_table_matches_this_one() -> None:
    """App.tsx keeps its own copy of this map to decide when the Combine button is
    enabled, kept in step by a comment and nothing else. If the two drift, the button
    lies about what the backend will accept."""
    if not APP_TSX.exists():
        pytest.skip("frontend/src/App.tsx not present")

    body = re.search(r"EXT_ALIASES[^{]*\{(.*?)\}", APP_TSX.read_text(), re.S)
    assert body is not None, "EXT_ALIASES not found in App.tsx"

    frontend = dict(re.findall(r"'([^']+)':\s*'([^']+)'", body.group(1)))
    assert frontend == SUFFIX_ALIASES


# Rejection paths


def test_an_empty_list_is_rejected(work_dirs: WorkDirs) -> None:
    assert combine(work_dirs, []) is False


def test_a_missing_file_is_rejected(work_dirs: WorkDirs) -> None:
    assert combine(work_dirs, ["nope.txt"]) is False


def test_mixed_extensions_are_rejected(work_dirs: WorkDirs) -> None:
    """The module's own comment records the old behaviour: a .pdf among .txt files
    landed in the text branch and its raw bytes went into the output as junk."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.txt").write_text("alpha\n")
    (input_dir / "b.md").write_text("beta\n")

    assert combine(work_dirs, ["a.txt", "b.md"]) is False
    assert list(output_dir.iterdir()) == []


def test_an_unsupported_format_is_rejected_by_name(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    """Binary files once went to the text branch and failed with a misleading UTF-16
    error."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    (input_dir / "b.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")

    assert combine(work_dirs, ["a.mp4", "b.mp4"]) is False
    assert "Can't combine .mp4 files yet" in capsys.readouterr().out
    assert list(output_dir.iterdir()) == []


def test_office_files_without_libreoffice_fail_with_the_install_hint(
    work_dirs: WorkDirs, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs
    Document().save(input_dir / "a.docx")
    Document().save(input_dir / "b.docx")
    monkeypatch.setattr(pptx_pdf, "_find_libreoffice", lambda: None)

    assert combine(work_dirs, ["a.docx", "b.docx"]) is False
    assert "LibreOffice not found" in capsys.readouterr().out
    assert list(output_dir.iterdir()) == []


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("libreoffice", "soffice")),
    reason="LibreOffice is not on PATH",
)
def test_word_files_are_rendered_and_merged_into_one_pdf(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    for name, text in (("b.docx", "second"), ("a.docx", "first")):
        doc = Document()
        doc.add_paragraph(text)
        doc.save(input_dir / name)

    assert combine(work_dirs, ["a.docx", "b.docx"]) is True
    with fitz.open(output_dir / "a_combined.pdf") as pdf:
        assert [page.get_text().strip() for page in pdf] == ["first", "second"]


def notebook(*sources: str, cell_id: str | None = None) -> str:
    """A minimal v4 notebook with one code cell per source."""
    cells = [{"cell_type": "code", "source": s, "metadata": {}, "outputs": [],
              "execution_count": None} for s in sources]
    if cell_id:
        for cell in cells:
            cell["id"] = cell_id
    return json.dumps({"cells": cells, "metadata": {"kernelspec": {"name": "python3"}},
                       "nbformat": 4, "nbformat_minor": 5})


def test_notebooks_are_joined_cell_by_cell(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.ipynb").write_text(notebook("x = 1", "y = 2"))
    (input_dir / "b.ipynb").write_text(notebook("print(x)"))

    assert combine(work_dirs, ["a.ipynb", "b.ipynb"]) is True
    combined = json.loads((output_dir / "a_combined.ipynb").read_text(encoding="utf-8"))
    assert [c["source"] for c in combined["cells"]] == ["x = 1", "y = 2", "print(x)"]
    assert combined["metadata"]["kernelspec"]["name"] == "python3"


def test_a_notebook_combined_with_its_copy_gets_unique_cell_ids(work_dirs: WorkDirs) -> None:
    """Jupyter requires unique cell ids, and a copy of a notebook repeats every one."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.ipynb").write_text(notebook("x = 1", cell_id="abc"))
    (input_dir / "b.ipynb").write_text(notebook("x = 1", cell_id="abc"))

    assert combine(work_dirs, ["a.ipynb", "b.ipynb"]) is True
    combined = json.loads((output_dir / "a_combined.ipynb").read_text(encoding="utf-8"))
    ids = [c["id"] for c in combined["cells"]]
    assert ids[0] == "abc" and len(set(ids)) == 2


def test_json_that_is_not_a_notebook_is_rejected(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.ipynb").write_text(notebook("x = 1"))
    (input_dir / "b.ipynb").write_text('{"name": "not a notebook"}')

    assert combine(work_dirs, ["a.ipynb", "b.ipynb"]) is False
    assert "b.ipynb is not a Jupyter notebook" in capsys.readouterr().out
    assert list(output_dir.iterdir()) == []


def test_json_files_are_each_wrapped_as_one_entry(work_dirs: WorkDirs) -> None:
    """Two record lists stay two lists, not one flat list."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.json").write_text('[{"name": "Ann"}, {"name": "Bo"}]')
    (input_dir / "b.json").write_text('{"name": "Cy"}')

    assert combine(work_dirs, ["a.json", "b.json"]) is True
    assert json.loads((output_dir / "a_combined.json").read_text(encoding="utf-8")) == [
        [{"name": "Ann"}, {"name": "Bo"}],
        {"name": "Cy"},
    ]


def test_toon_files_are_each_wrapped_as_one_entry(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.toon").write_text(toon_format.dumps({"name": "Ann"}))
    (input_dir / "b.toon").write_text(toon_format.dumps([1, 2]))

    assert combine(work_dirs, ["a.toon", "b.toon"]) is True
    combined = (output_dir / "a_combined.toon").read_text(encoding="utf-8")
    assert toon_format.loads(combined) == [{"name": "Ann"}, [1, 2]]


def test_an_invalid_json_file_is_named_in_the_error(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.json").write_text('{"x": 1}')
    (input_dir / "b.json").write_text('{"x": ')

    assert combine(work_dirs, ["a.json", "b.json"]) is False
    assert "b.json is not valid JSON" in capsys.readouterr().out
    assert list(output_dir.iterdir()) == []


def test_csv_files_with_different_columns_are_rejected(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.csv").write_text("x,y\n1,2\n")
    (input_dir / "b.csv").write_text("x,z\n3,4\n")

    assert combine(work_dirs, ["a.csv", "b.csv"]) is False
    assert "b.csv has different columns than a.csv" in capsys.readouterr().out
    assert list(output_dir.iterdir()) == []


# Combining


def test_two_spellings_of_one_format_are_accepted(work_dirs: WorkDirs) -> None:
    """This is the alias table doing its job end to end."""
    input_dir, output_dir = work_dirs
    Image.new("RGB", (8, 8), "red").save(input_dir / "one.jpg", "JPEG")
    Image.new("RGB", (8, 8), "blue").save(input_dir / "two.jpeg", "JPEG")

    assert combine(work_dirs, ["one.jpg", "two.jpeg"]) is True
    assert (output_dir / "one_combined.jpg").exists()


def test_images_are_stacked_vertically(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    Image.new("RGB", (8, 8), "red").save(input_dir / "one.png", "PNG")
    Image.new("RGB", (8, 8), "blue").save(input_dir / "two.png", "PNG")

    assert combine(work_dirs, ["one.png", "two.png"]) is True
    with Image.open(output_dir / "one_combined.png") as img:
        assert img.size == (8, 16)


def test_heic_photos_are_stacked_into_a_jpg(
    work_dirs: WorkDirs, write_image: Callable[..., Path]
) -> None:
    """iPhone photos are HEIC. They once fell to the text branch and failed with a
    UTF-16 error."""
    input_dir, output_dir = work_dirs
    write_image(input_dir / "one.heic", "HEIF")
    write_image(input_dir / "two.heic", "HEIF", "blue")

    assert combine(work_dirs, ["one.heic", "two.heic"]) is True
    with Image.open(output_dir / "one_combined.jpg") as img:
        assert img.format == "JPEG"
        assert img.size == (8, 16)


def test_a_narrower_image_is_centred(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    Image.new("RGB", (4, 8), "red").save(input_dir / "one.png", "PNG")
    Image.new("RGB", (10, 8), "blue").save(input_dir / "two.png", "PNG")

    assert combine(work_dirs, ["one.png", "two.png"]) is True
    with Image.open(output_dir / "one_combined.png") as img:
        assert img.size == (10, 16)


def test_a_phone_photo_is_stacked_the_way_up_it_displays(work_dirs: WorkDirs) -> None:
    """A phone photo is stored sideways with an orientation tag, so stacking it as stored
    gives the wrong canvas."""
    input_dir, output_dir = work_dirs
    exif = Image.Exif()
    exif[0x0112] = 6
    for name in ("one.jpg", "two.jpg"):
        Image.new("RGB", (8, 4), "red").save(input_dir / name, "JPEG", exif=exif)

    assert combine(work_dirs, ["one.jpg", "two.jpg"]) is True
    with Image.open(output_dir / "one_combined.jpg") as img:
        assert img.size == (4, 16)


def test_transparent_areas_come_out_white_not_black(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(input_dir / "one.png", "PNG")
    Image.new("RGB", (4, 4), "red").save(input_dir / "two.png", "PNG")

    assert combine(work_dirs, ["one.png", "two.png"]) is True
    with Image.open(output_dir / "one_combined.png") as img:
        assert img.getpixel((1, 1)) == (255, 255, 255)


def test_text_files_keep_the_order_they_were_passed(work_dirs: WorkDirs) -> None:
    """The list order is deliberately left alone rather than sorted, so the caller
    decides the merge order."""
    input_dir, output_dir = work_dirs
    (input_dir / "one.txt").write_text("alpha\n")
    (input_dir / "two.txt").write_text("beta\n")

    assert combine(work_dirs, ["two.txt", "one.txt"]) is True
    merged = (output_dir / "two_combined.txt").read_text()
    assert merged.index("beta") < merged.index("alpha")


def test_csv_files_keep_one_header_and_every_row_in_order(work_dirs: WorkDirs) -> None:
    """A quoted newline inside a cell stays one cell, and the second header is dropped."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.csv").write_text('name,note\nAnn,"two\nlines"\n')
    (input_dir / "b.csv").write_text("name,note\n\nBo,hi\n")

    assert combine(work_dirs, ["a.csv", "b.csv"]) is True
    with open(output_dir / "a_combined.csv", newline="", encoding="utf-8") as f:
        assert list(csv.reader(f)) == [["name", "note"], ["Ann", "two\nlines"], ["Bo", "hi"]]


def test_combining_csv_detects_the_separator_per_file(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.csv").write_text("name,city\nAda,Paris\n")
    (input_dir / "b.csv").write_text("name;city\nBo;London\n")

    assert combine(work_dirs, ["a.csv", "b.csv"]) is True
    assert (output_dir / "a_combined.csv").read_text() == "name,city\nAda,Paris\nBo,London\n"


def test_a_separator_names_each_file_after_the_first(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "one.txt").write_text("alpha\n")
    (input_dir / "two.txt").write_text("beta\n")

    combine(work_dirs, ["one.txt", "two.txt"])
    merged = (output_dir / "one_combined.txt").read_text()

    assert merged.startswith("alpha")
    assert "File: two.txt" in merged
    assert "File: one.txt" not in merged


def test_an_input_prefix_on_the_path_is_tolerated(work_dirs: WorkDirs) -> None:
    """Callers pass names relative to the input folder, but 'input/a.txt' is an easy
    mistake to make and is stripped rather than treated as a missing file."""
    input_dir, output_dir = work_dirs
    (input_dir / "a.txt").write_text("alpha\n")
    (input_dir / "b.txt").write_text("beta\n")

    assert combine(work_dirs, ["input/a.txt", "input/b.txt"]) is True
    assert (output_dir / "a_combined.txt").exists()


def test_a_cp1252_text_file_is_decoded_not_dropped(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.txt").write_text("one", encoding="utf-8")
    (input_dir / "b.txt").write_bytes("caf\xe9".encode("cp1252"))

    assert combine(work_dirs, ["a.txt", "b.txt"]) is True
    assert "café" in (output_dir / "a_combined.txt").read_text(encoding="utf-8")


def test_an_unreadable_text_file_fails_the_combine(work_dirs: WorkDirs) -> None:
    input_dir, _ = work_dirs
    (input_dir / "a.txt").write_text("one", encoding="utf-8")
    (input_dir / "b.txt").mkdir()  # exists but cannot be read as a file

    assert combine(work_dirs, ["a.txt", "b.txt"]) is False


def test_a_utf16_text_file_fails_the_combine_instead_of_writing_junk(
    work_dirs: WorkDirs, capsys: pytest.CaptureFixture[str]
) -> None:
    input_dir, _ = work_dirs
    (input_dir / "a.txt").write_text("one", encoding="utf-8")
    (input_dir / "b.txt").write_text("two", encoding="utf-16")

    assert combine(work_dirs, ["a.txt", "b.txt"]) is False
    assert "UTF-16 is not supported" in capsys.readouterr().out


def test_windows_line_endings_are_turned_into_plain_newlines(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    (input_dir / "b.txt").write_bytes(b"three\r\n")

    assert combine(work_dirs, ["a.txt", "b.txt"]) is True
    assert b"\r" not in (output_dir / "a_combined.txt").read_bytes()


def test_a_16_bit_png_keeps_its_brightness(work_dirs: WorkDirs) -> None:
    """Pillow clips 16-bit values to 255 when converting, so this used to come out white."""
    input_dir, output_dir = work_dirs
    Image.new("I;16", (4, 4), 20000).save(input_dir / "one.png", "PNG")
    Image.new("RGB", (4, 4), "black").save(input_dir / "two.png", "PNG")

    assert combine(work_dirs, ["one.png", "two.png"]) is True

    with Image.open(output_dir / "one_combined.png") as img:
        red, green, blue = img.convert("RGB").getpixel((2, 2))
        assert 70 <= red <= 86 and 70 <= green <= 86 and 70 <= blue <= 86


def test_the_output_is_named_after_the_first_file(work_dirs: WorkDirs) -> None:
    """A fixed 'combined.<ext>' made a second combine replace the first in the UI's list."""
    input_dir, output_dir = work_dirs
    for name in ("report.txt", "notes.txt", "draft.txt", "final.txt"):
        (input_dir / name).write_text(name)

    assert combine(work_dirs, ["report.txt", "notes.txt"]) is True
    assert combine(work_dirs, ["draft.txt", "final.txt"]) is True
    assert sorted(p.name for p in output_dir.iterdir()) == ["draft_combined.txt", "report_combined.txt"]


def test_combines_sharing_a_first_file_get_the_same_name(work_dirs: WorkDirs) -> None:
    """The name only follows the first file, so the UI tells these combines apart itself."""
    input_dir, output_dir = work_dirs
    for name in ("report.txt", "notes.txt", "appendix.txt"):
        (input_dir / name).write_text(name)

    assert combine(work_dirs, ["report.txt", "notes.txt"]) is True
    assert combine(work_dirs, ["report.txt", "appendix.txt"]) is True
    assert [p.name for p in output_dir.iterdir()] == ["report_combined.txt"]
    assert "appendix" in (output_dir / "report_combined.txt").read_text()
