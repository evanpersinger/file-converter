"""Tests for html_md.py. These run the real pandoc, so they need it installed."""

from pathlib import Path

import html_md

WorkDirs = tuple[Path, Path]


def test_drops_wrappers_but_keeps_text_and_merged_cell_tables(work_dirs: WorkDirs) -> None:
    input_dir, output_dir = work_dirs
    page = (
        '<h1>Title</h1><div class="box"><p>café “quoted”</p></div>'
        '<table><tr><th colspan="2">Merged</th></tr><tr><td>a</td><td>b</td></tr></table>'
    )
    (input_dir / "page.htm").write_bytes(page.encode("cp1252"))

    summary = html_md.convert_html_to_markdown(input_dir, output_dir)

    assert "page.md" in summary
    text = (output_dir / "page.md").read_text(encoding="utf-8")
    assert "# Title" in text
    assert "café “quoted”" in text
    assert "<div" not in text
    assert 'colspan="2"' in text
