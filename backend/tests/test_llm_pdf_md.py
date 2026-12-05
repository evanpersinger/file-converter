"""Tests for llm_pdf_md.py's local (Ollama) and Anthropic paths.

Ollama and the Anthropic SDK are both mocked, no network calls, no real API key, no
Ollama server needed to run this file. The OpenAI path only wraps the third-party
vision_parse library, so only the settings we build it with are covered here, mocking
vision_parse's internals would just be testing that library, not our code.
"""

import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest
import requests

import llm_pdf_md


# --- helpers -------------------------------------------------------------------------
def _make_pdf(path: Path, pages: int = 1, width: float = 595, height: float = 842) -> None:
    """Write a real, minimal PDF with `pages` blank pages (A4 unless sized), so fitz can open it for real."""
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page(width=width, height=height)
    doc.save(path)
    doc.close()


def _make_encrypted_pdf(path: Path) -> None:
    doc = fitz.open()
    doc.new_page()
    doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    doc.close()


class FakeResponse:
    """Stands in for requests.Response, only the two methods llm_pdf_md calls."""

    def __init__(self, json_data: dict | None = None, status_code: int = 200) -> None:
        self._json = json_data if json_data is not None else {}
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} error")

    def json(self) -> dict:
        return self._json


@pytest.fixture
def ollama_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the /api/version reachability check in convert_pdf_to_markdown_local pass."""
    monkeypatch.setattr(llm_pdf_md.requests, "get", lambda *a, **k: FakeResponse())


# --- convert_pdf_to_markdown_local: folder-loop behavior -----------------------------
def test_local_reports_when_input_is_empty(work_dirs, ollama_reachable) -> None:
    input_dir, output_dir = work_dirs
    result = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)
    assert result == "No PDF files found in input folder"


def test_local_reports_when_only_markdown_present(work_dirs, ollama_reachable) -> None:
    input_dir, output_dir = work_dirs
    (input_dir / "notes.md").write_text("hi")
    result = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)
    assert result == "That file is already in md format"


def test_local_reports_when_ollama_is_unreachable(
    work_dirs, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")

    def raise_connection_error(*_args, **_kwargs):
        raise requests.exceptions.ConnectionError()

    monkeypatch.setattr(llm_pdf_md.requests, "get", raise_connection_error)
    posts: list[dict] = []
    monkeypatch.setattr(llm_pdf_md.requests, "post", lambda *a, **k: posts.append(k))

    result = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert result.startswith("Error: Ollama not reachable")
    assert posts == []  # never even tried to convert a page


def test_local_converts_multi_page_pdf_in_page_order(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf", pages=2)
    calls: list[dict] = []

    def fake_post(url, json, timeout):
        calls.append(json)
        return FakeResponse({"message": {"content": f"Page {len(calls)} content"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "doc.md" in summary
    markdown = (output_dir / "doc.md").read_text(encoding="utf-8")
    assert markdown == "Page 1 content\n\nPage 2 content"
    assert len(calls) == 2


@pytest.mark.parametrize("skip_pictures", [False, True])
def test_local_asks_to_skip_pictures_only_when_told_to(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch, skip_pictures: bool
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")
    prompts: list[str] = []

    def fake_post(url, json, timeout):
        prompts.append(json["messages"][0]["content"])
        return FakeResponse({"message": {"content": "Page content"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    llm_pdf_md.convert_pdf_to_markdown_local(
        "qwen3.5:9b", input_dir, output_dir, skip_pictures=skip_pictures
    )

    assert (llm_pdf_md._SKIP_PICTURES_PROMPT in prompts[0]) is skip_pictures


def test_local_skips_a_page_that_fails_and_keeps_converting_the_rest(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf", pages=3)
    calls: list[dict] = []

    def fake_post(url, json, timeout):
        calls.append(json)
        if len(calls) == 2:
            raise requests.exceptions.ReadTimeout("timed out")
        return FakeResponse({"message": {"content": f"Page {len(calls)} content"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    markdown = (output_dir / "doc.md").read_text(encoding="utf-8")
    assert markdown == "Page 1 content\n\nPage 3 content"
    assert len(calls) == 3
    assert "Converted 1 file(s)" in summary


def test_local_stops_after_the_current_page_when_cancelled(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf", pages=3)
    calls: list[dict] = []

    def fake_post(url, json, timeout):
        calls.append(json)
        return FakeResponse({"message": {"content": f"Page {len(calls)} content"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    # should_cancel is checked before each page starts, so it turning true after the
    # first call means page 1 finishes and page 2 never starts.
    summary = llm_pdf_md.convert_pdf_to_markdown_local(
        "qwen3.5:9b", input_dir, output_dir, should_cancel=lambda: len(calls) >= 1
    )

    # The page count reported must reflect pages actually attempted (1), not the PDF's
    # full page count (3), a cancelled file isn't "3/3 pages" just because it has 3 pages.
    assert "(1/1 pages succeeded)" in capsys.readouterr().out

    assert len(calls) == 1
    assert (output_dir / "doc.md").read_text(encoding="utf-8") == "Page 1 content"
    assert "Converted 1 file(s)" in summary


@pytest.mark.parametrize("batch_limit, rests", [(1, 1), (10**9, 0)])
def test_local_rests_between_files_only_when_the_batch_is_over_the_size_limit(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch, batch_limit: int, rests: int
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "a.pdf")
    _make_pdf(input_dir / "b.pdf")
    monkeypatch.setattr(llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": "text"}}))
    monkeypatch.setattr(llm_pdf_md, "BATCH_PAUSE_BYTES", batch_limit)
    sleeps: list[int] = []
    monkeypatch.setattr(llm_pdf_md.time, "sleep", sleeps.append)

    llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    # One rest between the two files, none after the last one.
    assert sleeps == [llm_pdf_md.PAUSE_SECONDS] * rests


def test_local_reports_no_content_when_cancelled_before_any_page(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")
    posts: list[dict] = []
    monkeypatch.setattr(llm_pdf_md.requests, "post", lambda *a, **k: posts.append(k))

    summary = llm_pdf_md.convert_pdf_to_markdown_local(
        "qwen3.5:9b", input_dir, output_dir, should_cancel=lambda: True
    )

    assert posts == []
    assert "No files converted" in summary


def test_local_stops_picking_up_new_files_once_cancelled(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "a.pdf")
    _make_pdf(input_dir / "b.pdf")
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": "text"}})
    )
    # Cancel takes effect once the first file has landed in output/, before the loop
    # picks up the second one.
    summary = llm_pdf_md.convert_pdf_to_markdown_local(
        "qwen3.5:9b", input_dir, output_dir, should_cancel=lambda: any(output_dir.iterdir())
    )

    assert len(list(output_dir.iterdir())) == 1
    assert "Converted 1 file(s)" in summary


def test_local_recognizes_uppercase_pdf_extension(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "SCAN.PDF")
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": "x"}})
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "SCAN.md" in summary
    assert (output_dir / "SCAN.md").exists()


def test_local_sends_deterministic_options_and_the_chosen_model(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression check: temperature=0 and the 30s keep_alive are actually on the
    request, and the model the caller asked for is the one that gets sent."""
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")
    calls: list[dict] = []

    def fake_post(url, json, timeout):
        calls.append(json)
        return FakeResponse({"message": {"content": "text"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    llm_pdf_md.convert_pdf_to_markdown_local("gemma4:12b", input_dir, output_dir)

    assert calls[0]["model"] == "gemma4:12b"
    assert calls[0]["options"]["temperature"] == 0
    assert calls[0]["keep_alive"] == llm_pdf_md.OLLAMA_KEEP_ALIVE


# --- local_page_dpi: oversize pages are rendered smaller ------------------------------
@pytest.mark.parametrize(
    "width, height, capped",
    [(612, 792, False), (2903, 2177, True)],
    ids=["letter", "photo-sized"],  # the second is a 4032x3024 photo embedded at 100 DPI
)
def test_local_page_dpi_only_lowers_the_dpi_for_pages_that_would_render_too_big(
    width: float, height: float, capped: bool
) -> None:
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)

    dpi = llm_pdf_md.local_page_dpi(page)
    pixmap = page.get_pixmap(dpi=dpi)
    doc.close()

    assert (dpi < llm_pdf_md.LOCAL_RENDER_DPI) == capped
    assert pixmap.width * pixmap.height <= llm_pdf_md.MAX_LOCAL_PAGE_PIXELS


def test_local_sends_an_image_within_the_pixel_cap_for_an_oversize_page(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A photo turned into a PDF has a page many inches wide. At the full 200 DPI the image is
    too big for a local model to read before the timeout, so the one Ollama gets is capped."""
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "photo.pdf", width=2903, height=2177)
    calls: list[dict] = []

    def fake_post(url, json, timeout):
        calls.append(json)
        return FakeResponse({"message": {"content": "text"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    image = fitz.Pixmap(base64.b64decode(calls[0]["messages"][0]["images"][0]))
    assert image.width * image.height <= llm_pdf_md.MAX_LOCAL_PAGE_PIXELS


@pytest.mark.parametrize(
    "convert",
    [
        llm_pdf_md.convert_pdf_to_markdown_openai,
        llm_pdf_md.convert_pdf_to_markdown_anthropic,
        llm_pdf_md.convert_pdf_to_markdown_local,
    ],
)
def test_conversions_require_a_model_instead_of_defaulting_to_one(convert) -> None:
    """Nothing may run, or bill, on a model the user didn't choose."""
    with pytest.raises(TypeError):
        convert()


def test_local_reports_password_protected_pdf_as_a_per_file_error(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_encrypted_pdf(input_dir / "locked.pdf")
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": "x"}})
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "No files converted" in summary
    assert "password protected" in summary


def test_local_reports_malformed_ollama_response_as_a_per_file_error(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Ollama response missing the expected "message" key shouldn't crash the run,
    it should show up as that file's error, same as any other conversion failure."""
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"unexpected": "shape"})
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "No files converted" in summary
    assert "doc.pdf" in summary


def test_local_reports_empty_page_content_as_no_content(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "blank.pdf")
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": ""}})
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "conversion returned no content" in summary


def test_local_reports_all_empty_pages_as_no_content(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Joining several empty pages with "\\n\\n" produces a non-empty, whitespace-only
    string. That must still be reported as no content, not written out as a fake success."""
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "blank.pdf", pages=2)
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": ""}})
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "conversion returned no content" in summary
    assert not (output_dir / "blank.md").exists()


def test_page_drops_the_prompt_a_small_model_repeats_back(monkeypatch: pytest.MonkeyPatch) -> None:
    prompt = "Transcribe this page."
    reply = f"{prompt}\n\n# Real heading\n\nBody text."
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": reply}})
    )

    assert llm_pdf_md._convert_page_ollama("img", "qwen3.5:2b", prompt) == "# Real heading\n\nBody text."


def test_page_drops_a_partial_prompt_echo_with_curly_apostrophes(monkeypatch: pytest.MonkeyPatch) -> None:
    prompt = "Transcribe the page exactly. Copy it as it is, even if it doesn't make sense. Begin directly."
    echo = "Copy it as it is, even if it doesn’t make sense. Begin directly."
    reply = f"{echo}\n\nNov 20\nvery important topic"
    monkeypatch.setattr(
        llm_pdf_md.requests, "post", lambda *a, **k: FakeResponse({"message": {"content": reply}})
    )

    assert llm_pdf_md._convert_page_ollama("img", "qwen3.5:2b", prompt) == "Nov 20\nvery important topic"


@pytest.mark.parametrize(
    ("model", "expected_prompt"),
    [("glm-ocr:q8_0", llm_pdf_md.OCR_PROMPT), ("qwen3.5:2b", "Transcribe this page.")],
)
def test_page_sends_an_ocr_model_the_short_prompt(
    model: str, expected_prompt: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = []

    def fake_post(*args, json, **kwargs):
        sent.append(json["messages"][0]["content"])
        return FakeResponse({"message": {"content": "text"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    llm_pdf_md._convert_page_ollama("img", model, "Transcribe this page.")

    assert sent == [expected_prompt]


def test_local_continues_after_one_pdf_fails_mid_batch(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One PDF's Ollama call blows up; the batch doesn't abort, the other PDF still
    converts, and the summary reports both outcomes."""
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "a.pdf")
    _make_pdf(input_dir / "b.pdf")
    call_count = 0

    def fake_post(url, json, timeout):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise requests.exceptions.ConnectionError("dropped")
        return FakeResponse({"message": {"content": "converted text"}})

    monkeypatch.setattr(llm_pdf_md.requests, "post", fake_post)

    summary = llm_pdf_md.convert_pdf_to_markdown_local("qwen3.5:9b", input_dir, output_dir)

    assert "Converted 1 file(s)" in summary
    assert "1 failed" in summary
    assert len(list(output_dir.glob("*.md"))) == 1


# --- list_ollama_models ----------------------------------------------------------------
def test_list_ollama_models_parses_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm_pdf_md.requests,
        "get",
        lambda *a, **k: FakeResponse(
            {"models": [{"name": "qwen3.5:9b"}, {"name": "gemma4:12b"}]}
        ),
    )
    assert llm_pdf_md.list_ollama_models() == ["qwen3.5:9b", "gemma4:12b"]


def test_list_ollama_models_sorts_by_size_with_effective_size_tags_next_to_plain_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["gemma4:12b", "qwen3.5:9b", "gemma4:e4b", "qwen3.5:4b"]
    monkeypatch.setattr(
        llm_pdf_md.requests,
        "get",
        lambda *a, **k: FakeResponse({"models": [{"name": n} for n in names]}),
    )
    assert llm_pdf_md.list_ollama_models() == ["gemma4:e4b", "qwen3.5:4b", "qwen3.5:9b", "gemma4:12b"]


def test_list_ollama_models_puts_a_model_with_no_size_in_its_tag_where_its_known_size_belongs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["qwen3.5:2b", "glm-ocr:q8_0", "unsized:latest"]
    monkeypatch.setattr(
        llm_pdf_md.requests,
        "get",
        lambda *a, **k: FakeResponse({"models": [{"name": n} for n in names]}),
    )
    assert llm_pdf_md.list_ollama_models() == ["glm-ocr:q8_0", "qwen3.5:2b", "unsized:latest"]


# --- _prompt_for_local_model -----------------------------------------------------------
def test_prompt_valid_number_picks_that_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b", "gemma4:12b"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "2")

    assert llm_pdf_md._prompt_for_local_model() == "gemma4:12b"


@pytest.mark.parametrize("bad_choice", ["", "abc", "0", "99", "-1", "1.5"])
def test_prompt_asks_again_instead_of_picking_a_model_for_the_user(
    monkeypatch: pytest.MonkeyPatch, bad_choice: str
) -> None:
    """A blank or invalid answer must not fall back to a default model: it asks again, and
    the model returned is the one picked on the second try."""
    monkeypatch.setattr(llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b", "gemma4:12b"])
    answers = iter([bad_choice, "2"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    assert llm_pdf_md._prompt_for_local_model() == "gemma4:12b"


def test_prompt_exits_when_no_models_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_pdf_md, "list_ollama_models", lambda: [])

    with pytest.raises(SystemExit, match="No Ollama models installed"):
        llm_pdf_md._prompt_for_local_model()


def test_prompt_exits_when_ollama_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_connection_error():
        raise requests.exceptions.ConnectionError()

    monkeypatch.setattr(llm_pdf_md, "list_ollama_models", raise_connection_error)

    with pytest.raises(SystemExit, match="Could not reach Ollama"):
        llm_pdf_md._prompt_for_local_model()


# --- _convert_pdf_anthropic --------------------------------------------------------------
class _FakeStream:
    def __init__(self, message: SimpleNamespace) -> None:
        self._message = message

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def get_final_message(self) -> SimpleNamespace:
        return self._message


class _FakeAnthropicClient:
    """Stands in for anthropic.Anthropic, only the .messages.stream(...) call chain
    that _convert_pdf_anthropic actually uses."""

    def __init__(self, message: SimpleNamespace) -> None:
        self.messages = SimpleNamespace(stream=lambda **kwargs: _FakeStream(message))


def test_anthropic_raises_when_claude_refuses(tmp_path: Path) -> None:
    pdf_path = tmp_path / "doc.pdf"
    _make_pdf(pdf_path)
    client = _FakeAnthropicClient(SimpleNamespace(stop_reason="refusal", content=[]))

    with pytest.raises(RuntimeError, match="declined"):
        llm_pdf_md._convert_pdf_anthropic(client, pdf_path, llm_pdf_md.ANTHROPIC_MODELS[0])


def test_anthropic_raises_when_output_is_cut_off(tmp_path: Path) -> None:
    pdf_path = tmp_path / "doc.pdf"
    _make_pdf(pdf_path)
    client = _FakeAnthropicClient(SimpleNamespace(stop_reason="max_tokens", content=[]))

    with pytest.raises(RuntimeError, match="too long"):
        llm_pdf_md._convert_pdf_anthropic(client, pdf_path, llm_pdf_md.ANTHROPIC_MODELS[0])


def test_anthropic_returns_empty_string_when_there_are_no_text_blocks(tmp_path: Path) -> None:
    """A response with no text blocks (e.g. thinking-only) comes back empty rather than
    raising, so the shared _convert_all reports it as a real failed conversion instead
    of silently writing an empty file."""
    pdf_path = tmp_path / "doc.pdf"
    _make_pdf(pdf_path)
    message = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="thinking", text=None)]
    )
    client = _FakeAnthropicClient(message)

    assert llm_pdf_md._convert_pdf_anthropic(client, pdf_path, llm_pdf_md.ANTHROPIC_MODELS[0]) == ""


# --- Ollama error messages ---------------------------------------------------------------
def test_ollama_error_body_is_shown_instead_of_the_bare_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ollama puts the real reason in the JSON body; it must reach the user, not just "500"."""
    monkeypatch.setattr(
        llm_pdf_md.requests,
        "post",
        lambda *a, **k: FakeResponse({"error": "model runner crashed: out of memory"}, status_code=500),
    )

    with pytest.raises(requests.exceptions.HTTPError, match="Ollama: model runner crashed: out of memory"):
        llm_pdf_md._convert_page_ollama("aW1n", "qwen3.5:9b")


def test_ollama_error_without_a_json_body_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    class NotJson(FakeResponse):
        def json(self) -> dict:
            raise ValueError("not json")

    monkeypatch.setattr(llm_pdf_md.requests, "post", lambda *a, **k: NotJson(status_code=502))

    with pytest.raises(requests.exceptions.HTTPError, match="502"):
        llm_pdf_md._convert_page_ollama("aW1n", "qwen3.5:9b")


def test_ollama_page_error_reason_reaches_the_summary(
    work_dirs, ollama_reachable, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, output_dir = work_dirs
    _make_pdf(input_dir / "doc.pdf")
    monkeypatch.setattr(
        llm_pdf_md.requests,
        "post",
        lambda *a, **k: FakeResponse({"error": 'model "nope" not found, try pulling it first'}, status_code=404),
    )

    summary = llm_pdf_md.convert_pdf_to_markdown_local("nope", input_dir, output_dir)

    assert 'model "nope" not found' in summary


# --- OpenAI parser settings ----------------------------------------------------------
@pytest.mark.parametrize("fails_in_base64", [False, True])
def test_the_openai_parser_sends_each_page_only_once(
    monkeypatch: pytest.MonkeyPatch, fails_in_base64: bool
) -> None:
    """vision_parse's detailed_extraction sends every page image twice, an analysis call
    before the Markdown call, and OpenAI bills both. Checked for the URL-mode fallback too."""
    built: list[dict] = []

    def fake_parser(**settings):
        built.append(settings)
        if fails_in_base64 and settings["image_mode"] == "base64":
            raise RuntimeError("base64 mode unavailable")
        return settings

    monkeypatch.setitem(sys.modules, "vision_parse", SimpleNamespace(VisionParser=fake_parser))

    llm_pdf_md._build_parser("test-key", "gpt-4o")

    assert built[-1]["detailed_extraction"] is False
    assert built[-1]["image_mode"] == ("url" if fails_in_base64 else "base64")
