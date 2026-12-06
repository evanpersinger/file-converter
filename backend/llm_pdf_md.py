"""Convert PDFs in input/ to Markdown in output/ using an LLM. Slower than pdf_md.py.

OpenAI path needs OPENAI_API_KEY, Claude path needs ANTHROPIC_API_KEY (env or .env), both
cost money. Local path needs Ollama running with a vision model pulled, free.
"""

import asyncio
import base64
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import anthropic
import fitz  # PyMuPDF
import requests
from dotenv import load_dotenv

from batch_convert import INPUT_DIR, OUTPUT_DIR, summarize

load_dotenv()


def not_cancelled() -> bool:
    """The default cancel check: never cancel. server.py passes a job's own check instead."""
    return False


OPENAI_MODELS = ["gpt-4o-mini", "gpt-4o"]  # vision_parse only supports these two for OpenAI
ANTHROPIC_MODELS = ["claude-haiku-4-5-20251001", "claude-sonnet-5"]  # weakest first, same as the other menus
# vision-capable local models, must be pulled via `ollama pull <model>`. qwen3-vl must be an
# -instruct tag: the default (thinking) tags ignore think=False and loop until the page times out.
OLLAMA_MODELS = ["qwen3.5:4b", "qwen3.5:2b", "glm-ocr:q8_0", "qwen3-vl:2b-instruct", "qwen3-vl:4b-instruct"]
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_KEEP_ALIVE = "15s"  # stop running the model 15 seconds after script completes conversion, overrides Ollama's 5 min default
OLLAMA_NUM_CTX = 16384  # tokens of context reserved per request, Ollama's 32768 default holds far more than one page and costs RAM
_MODEL_DISPLAY_NAMES = {"claude-haiku-4-5-20251001": "claude-haiku-4.5"}  # friendlier label for the CLI menu, actual model id is unchanged
LOCAL_RENDER_DPI = 200  # readable for a vision model without ballooning image size/latency
MAX_LOCAL_PAGE_PIXELS = 4_000_000  # Letter and A4 at 200 DPI fit (about 3.7M and 3.9M), so only oversize pages render lower
OLLAMA_PAGE_TIMEOUT_SECONDS = 60  # a page taking longer than this is treated as stuck, not just slow
BATCH_PAUSE_BYTES = 100 * 1024 * 1024  # a batch totalling more than this gets a rest between files
PAUSE_SECONDS = 30
# Printed when Claude hits its output limit. server.py repeats it in the result log.
CUT_OFF_NOTE = "Cut off partway, the PDF is too long for one reply. The file only holds what Claude wrote before that."
MIN_ECHO_CHARS = 20  # a reply's first paragraph shorter than this is never taken for an echo of the prompt
OCR_MODEL_PREFIX = "glm-ocr"  # OCR models can't follow a long instruction, they echo it back
OCR_PROMPT = "Text Recognition:"  # the short fixed prompt glm-ocr is built for

_DOCUMENT_PROMPT = (
    "Convert this PDF to Markdown. Reproduce the text faithfully and completely, do not "
    "summarize or paraphrase. Keep headings, lists, and emphasis. Render tables as "
    "Markdown tables and equations as LaTeX. Separate pages with a blank line. Output "
    "only the Markdown, with no preamble or commentary."
)

_PAGE_PROMPT = (
    "Convert this page image to Markdown. Reproduce the text faithfully and completely, do "
    "not summarize or paraphrase. Keep headings, lists, and emphasis. Render tables as "
    "Markdown tables and equations as LaTeX. Output only the Markdown for this page, with no "
    "preamble or commentary."
)

# Added to _PAGE_PROMPT on the local path when the user asks to leave pictures out
_SKIP_PICTURES_PROMPT = (
    "Skip any picture that has no text in it (photos, paintings, drawings and so on): do not "
    "describe it and do not add an image link or placeholder for it. Still transcribe any text "
    "that appears inside a picture."
)


# OpenAI (via vision-parse)
def _build_parser(api_key: str, model: str):
    """Build the VisionParser, falling back to URL mode if base64 is unavailable.

    vision_parse is imported here, not at module scope, because it calls
    nest_asyncio.apply() on import and that raises under uvloop. Keeping it inside this
    function means only the OpenAI path needs `--loop asyncio`, not the whole module.
    """
    from vision_parse import VisionParser

    # Try "base64" mode first as it's more reliable than "url" for local files
    try:
        return VisionParser(
            model_name=model,                   # OpenAI model for processing
            api_key=api_key,                    # API key from environment
            temperature=0,                      # Deterministic, faithful extraction (no paraphrasing)
            image_mode="base64",                # Process images as base64 (more reliable than URL)
            # On, it sends each page image twice (an analysis call, then the Markdown call),
            # billing it twice. _PAGE_PROMPT already asks for tables and LaTeX equations.
            detailed_extraction=False,
            enable_concurrency=False,           # Disable concurrency to avoid connection issues
            custom_prompt=_PAGE_PROMPT, # vision_parse calls per page, same shape as the local path
        )
    except Exception as e:
        # Fallback to URL mode if base64 doesn't work
        print(f"Warning: Could not initialize with base64 mode, trying URL mode: {e}")
        return VisionParser(
            model_name=model,
            api_key=api_key,
            temperature=0,
            image_mode="url",
            detailed_extraction=False,
            enable_concurrency=False,
            custom_prompt=_PAGE_PROMPT,
        )


def _convert_pdf_openai(
    parser, pdf_path: Path, should_cancel: Callable[[], bool] = not_cancelled
) -> tuple[str, list[int], int]:
    """Transcribe the PDF with OpenAI one page at a time. See _convert_each_page for what
    comes back.

    The SDK inside vision_parse already retries rate limits and dropped connections.
    """

    def convert_page(page: fitz.Page) -> str:
        try:
            # The per-page step of parser.convert_pdf. That one returns nothing at all when
            # any page fails, losing pages already paid for, so the loop is ours.
            return asyncio.run(parser._convert_page(page, page.number))
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:
            # vision_parse's errors derive from BaseException, so `except Exception` misses them
            raise RuntimeError(str(e)) from e

    return _convert_each_page(pdf_path, convert_page, should_cancel)


# Anthropic (Claude reads the PDF directly)
def _convert_pdf_anthropic(client: anthropic.Anthropic, pdf_path: Path, model: str) -> str:
    """Send one PDF to Claude as a document block and return the Markdown it writes back.

    Streams the response so long documents do not hit the HTTP timeout. The SDK already
    retries rate limits, server errors, and dropped connections, so there is no retry
    loop here.
    """
    pdf_b64 = base64.standard_b64encode(pdf_path.read_bytes()).decode("ascii")

    with client.messages.stream(
        model=model,
        max_tokens=64000,
        # Transcribing a PDF needs little reasoning. Low effort keeps thinking short, which
        # is billed as output and counts against max_tokens.
        output_config={"effort": "low"},
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "document",
                    "source": {
                        "type": "base64",
                        "media_type": "application/pdf",
                        "data": pdf_b64,
                    },
                },
                {"type": "text", "text": _DOCUMENT_PROMPT},
            ],
        }],
    ) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise RuntimeError("Claude declined to process this PDF")

    text = "".join(block.text for block in message.content if block.type == "text")
    # Roughly 100 pages fit in one reply, fewer if dense. What came back is already paid
    # for, so it is kept.
    if message.stop_reason == "max_tokens":
        if not text.strip():
            raise RuntimeError("output was cut off before any text came back, the PDF is too long")
        print(CUT_OFF_NOTE)

    return text


def local_page_dpi(page: fitz.Page) -> int:
    """LOCAL_RENDER_DPI, or lower for a page that would render to more than MAX_LOCAL_PAGE_PIXELS.

    A photo turned into a PDF by jpg_pdf.py is embedded at 100 DPI, so its page is many inches
    wide and a fixed 200 DPI render of it is too big for a local model to read before the timeout.
    """
    area_in_square_inches = (page.rect.width / 72) * (page.rect.height / 72)
    return min(LOCAL_RENDER_DPI, int((MAX_LOCAL_PAGE_PIXELS / area_in_square_inches) ** 0.5))


# Local (Ollama reads each page as an image, no API key or internet needed)
def _convert_page_ollama(image_b64: str, model: str, prompt: str = _PAGE_PROMPT) -> str:
    """Send one image to the local Ollama vision model and return its Markdown.

    An OCR model gets OCR_PROMPT instead of the prompt passed in.
    """
    if model.startswith(OCR_MODEL_PREFIX):
        prompt = OCR_PROMPT
    response = requests.post(
        f"{OLLAMA_HOST}/api/chat",
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt, "images": [image_b64]}],
            "stream": False,
            # Faithful transcription, not conversation. The model's default (1) leaves room
            # to paraphrase; 0 keeps it deterministic, same reasoning as the OpenAI/Claude paths.
            "options": {"temperature": 0, "num_ctx": OLLAMA_NUM_CTX},
            # Transcription needs no reasoning. On models that support it (qwen3.5, etc.)
            # this skips the hidden chain-of-thought that otherwise runs before every page.
            "think": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
        },
        # A page that doesn't respond within this window is treated as failed and skipped
        # by the caller, rather than left to hang.
        timeout=OLLAMA_PAGE_TIMEOUT_SECONDS,
    )
    _raise_for_ollama_error(response)
    return _strip_markdown_fence(_strip_echoed_prompt(response.json()["message"]["content"], prompt))


def _strip_echoed_prompt(text: str, prompt: str) -> str:
    """Drop our prompt from the start of a reply that repeated it back, small models do.

    The echo can be only the tail of the prompt and can swap straight apostrophes for curly
    ones (glm-ocr does both), so a first paragraph that is a piece of the prompt is dropped too.
    """
    stripped = text.lstrip()
    if stripped.startswith(prompt):
        return stripped.removeprefix(prompt).lstrip()
    first_paragraph, _, rest = stripped.partition("\n\n")
    flat = _flatten(first_paragraph)
    if len(flat) >= MIN_ECHO_CHARS and flat in _flatten(prompt):
        return rest.lstrip()
    return text


def _flatten(text: str) -> str:
    """Collapse whitespace and curly apostrophes so two spellings of the same text compare equal."""
    return " ".join(text.replace("’", "'").split())


def _raise_for_ollama_error(response: requests.Response) -> None:
    """Raise with Ollama's own reason (out of memory, model not found, ...) on an error status.

    `raise_for_status` alone drops the response body, which is where Ollama puts the reason,
    so the user only saw "500 Server Error for url" and couldn't tell what to change.
    """
    if response.status_code < 400:
        return
    try:
        reason = response.json().get("error")
    except ValueError:
        reason = None
    if isinstance(reason, str) and reason.strip():
        raise requests.exceptions.HTTPError(
            f"Ollama: {reason.strip()} (HTTP {response.status_code})", response=response
        )
    response.raise_for_status()


def _strip_markdown_fence(text: str) -> str:
    """Drop a ```markdown (or ```md) fence the model wrapped around the whole page."""
    lines = text.strip().split("\n")
    if lines[0].strip().lower() not in ("```markdown", "```md"):
        return text
    lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines)


def _convert_pdf_local(
    pdf_path: Path,
    model: str,
    should_cancel: Callable[[], bool] = not_cancelled,
    skip_pictures: bool = False,
) -> tuple[str, list[int], int]:
    """Render each page of the PDF to an image and transcribe it with the local Ollama model.

    Page by page, since local vision models handle one image far more reliably than a whole
    multi-page document at once. See _convert_each_page for what comes back.
    """

    prompt = f"{_PAGE_PROMPT} {_SKIP_PICTURES_PROMPT}" if skip_pictures else _PAGE_PROMPT

    def convert_page(page: fitz.Page) -> str:
        png_bytes = page.get_pixmap(dpi=local_page_dpi(page)).tobytes("png")
        image_b64 = base64.standard_b64encode(png_bytes).decode("ascii")
        return _convert_page_ollama(image_b64, model, prompt)

    return _convert_each_page(pdf_path, convert_page, should_cancel)


# Shared by the two providers that go page by page
def _convert_each_page(
    pdf_path: Path, convert_page: Callable[[fitz.Page], str], should_cancel: Callable[[], bool]
) -> tuple[str, list[int], int]:
    """Run convert_page over every page of the PDF, in order.

    A page that fails to convert is left out of the returned text instead of failing the
    whole file, nothing about the failure is written into the markdown, it's only reported
    through the returned list. Raises that page's error when every page tried has failed.

    Returns (markdown, skipped page numbers, pages attempted). Pages attempted is less than
    the PDF's total page count when cancelled early.
    """
    doc = fitz.open(pdf_path)
    if doc.is_encrypted and not doc.authenticate(""):
        doc.close()
        raise ValueError("PDF is password protected")

    page_count = doc.page_count
    pages = []
    skipped = []
    attempted = 0
    last_error = None
    try:
        for i, page in enumerate(doc, start=1):
            # Checked before each page rather than mid-page: a page already in flight to
            # the model can't be interrupted, so this is the earliest safe stopping point.
            if should_cancel():
                print(f"\rCancelled after page {i - 1}/{page_count}")
                break
            print(f"\rConverting page {i}/{page_count} ({(i - 1) * 100 // page_count}%)", end="", flush=True)
            attempted += 1
            try:
                pages.append(convert_page(page))
            except Exception as e:
                print(f"\nSkipping page {i}/{page_count}, failed to convert: {e}")
                skipped.append(i)
                last_error = e
        else:
            print(f"\rConverting page {page_count}/{page_count} (100%)")  # only true once every page is actually done
    finally:
        doc.close()

    # Every page failed, an empty file would be useless, report it as a failed file instead.
    if attempted and len(skipped) == attempted:
        raise last_error

    return "\n\n".join(pages), skipped, attempted


_MODEL_SIZE = re.compile(r":e?(\d+(?:\.\d+)?)b\b", re.IGNORECASE)
UNTAGGED_MODEL_SIZES = {"glm-ocr:q8_0": 0.9}  # billions, for models whose tag has no size (`ollama show` has it)


def model_size(name: str) -> float:
    """Parameter count in billions read off the tag (`qwen3.5:9b` is 9.0, and Gemma's
    "effective" `gemma4:e4b` is 4.0), used as a stand-in for how strong a model is.
    A tag with no size looks in UNTAGGED_MODEL_SIZES, and is infinity if it isn't there."""
    if name in UNTAGGED_MODEL_SIZES:
        return UNTAGGED_MODEL_SIZES[name]
    match = _MODEL_SIZE.search(name)
    return float(match.group(1)) if match else float("inf")


def list_ollama_models() -> list[str]:
    """Return the names of models currently pulled in the local Ollama installation,
    weakest to strongest by the size in the tag (models with no size last), so the CLI
    menus and the web UI list them in the same order."""
    response = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=5)
    response.raise_for_status()
    names = [m["name"] for m in response.json().get("models", [])]
    return sorted(names, key=lambda name: (model_size(name), name))


# Shared folder loop
def rest_between_files() -> None:
    print(f"Pausing {PAUSE_SECONDS}s before the next file")
    time.sleep(PAUSE_SECONDS)


def _convert_all(
    convert_one: Callable[[Path], tuple[str, list[int], int | None]],
    input_dir: str | Path,
    output_dir: str | Path,
    should_cancel: Callable[[], bool],
    extensions: tuple[str, ...] = (".pdf",),
    kind: str = "PDF",
    error_tip: str | None = "If this is an image-based PDF, try converting the original JPG/PNG instead",
) -> str:
    """Run convert_one over every file in input_dir ending in one of extensions, and write
    each result to output_dir. Shared by llm_pdf_md and llm_md.

    convert_one takes a file path and returns (markdown, skipped page numbers, total page
    count), page count is None when there's no page-by-page count to report. kind names the
    files in the "none found" message, error_tip is printed after a file fails. No new file
    is started once should_cancel() is true.
    Returns a summary of what was converted, suitable for showing to a caller.
    """
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    entries = list(os.listdir(input_dir)) if input_dir.is_dir() else []
    names = [n for n in entries if n.lower().endswith(extensions)]

    # If there are no matching files but there are Markdown files, say so and stop
    if not names:
        if any(n.lower().endswith(".md") for n in entries):
            return "That file is already in md format"
        return f"No {kind} files found in input folder"

    converted = []
    errors = []
    needs_rest = sum((input_dir / n).stat().st_size for n in names) > BATCH_PAUSE_BYTES

    for i, name in enumerate(names):
        if needs_rest and i > 0:
            rest_between_files()
        if should_cancel():
            break
        path = input_dir / name

        try:
            print(f"Converting {name} to md")
            text, skipped, attempted = convert_one(path)
        except Exception as e:
            print(f"Error converting {name}: {e}")
            if error_tip:
                print(f"Tip: {error_tip}")
            errors.append(f"{name}: {e}")
            continue

        if not text or not text.strip():
            print(f"Failed to convert {name}")
            errors.append(f"{name}: conversion returned no content")
            continue

        out_md = f"{path.stem}.md"
        existed_before = (output_dir / out_md).exists()
        (output_dir / out_md).write_text(text, encoding="utf-8")

        if attempted is not None:
            print(f"Converted {name} to {out_md} ({attempted - len(skipped)}/{attempted} pages succeeded)")
            if skipped:
                print(f"Pages that failed to convert: {', '.join(map(str, skipped))}")
        else:
            print(f"Converted {name} to {out_md}")
        if existed_before:
            print(f"Overwrote existing file: {out_md}")
        converted.append(out_md)

    return summarize(converted, errors)


# Public entry points
def convert_pdf_to_markdown_openai(
    model: str,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
    should_cancel: Callable[[], bool] = not_cancelled,
) -> str:
    """Convert all PDF files in the input folder to Markdown using OpenAI's Vision API.

    Higher quality than the local pdf_md.py converter, but slower and it costs money.
    Requires OPENAI_API_KEY to be set in the environment or a .env file.

    Args:
        model: OpenAI model to use.
        input_dir: Folder holding the PDFs.
        output_dir: Folder the Markdown is written to.
        should_cancel: Checked before each file and page, true keeps the pages finished.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    # Check the API key here rather than at import time, so importing this module
    # never kills the calling process.
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return "Error: OPENAI_API_KEY not found. Please add OPENAI_API_KEY to your .env file"

    parser = _build_parser(api_key, model)
    return _convert_all(
        lambda pdf_path: _convert_pdf_openai(parser, pdf_path, should_cancel),
        input_dir, output_dir, should_cancel,
    )


def convert_pdf_to_markdown_anthropic(
    model: str,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
    should_cancel: Callable[[], bool] = not_cancelled,
) -> str:
    """Convert all PDF files in the input folder to Markdown using Anthropic's Claude.

    Higher quality than the local pdf_md.py converter, but slower and it costs money.
    Requires ANTHROPIC_API_KEY to be set in the environment or a .env file.
    Handles roughly 100 pages per PDF, fewer for dense text or tables. Longer PDFs
    are cut off at the 64K output cap, and the file holds what came before it.

    Args:
        model: Anthropic model to use.
        input_dir: Folder holding the PDFs.
        output_dir: Folder the Markdown is written to.
        should_cancel: Checked before each file, true stops the batch.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return "Error: ANTHROPIC_API_KEY not found. Please add ANTHROPIC_API_KEY to your .env file"

    client = anthropic.Anthropic()
    return _convert_all(
        lambda pdf_path: (_convert_pdf_anthropic(client, pdf_path, model), [], None),
        input_dir, output_dir, should_cancel,
    )


def convert_pdf_to_markdown_local(
    model: str,
    input_dir: str | Path = INPUT_DIR,
    output_dir: str | Path = OUTPUT_DIR,
    should_cancel: Callable[[], bool] = not_cancelled,
    skip_pictures: bool = False,
) -> str:
    """Convert all PDF files in the input folder to Markdown using a local Ollama vision model.

    Free, no API key or internet needed. Requires Ollama running locally with a vision-capable
    model pulled. Slower than the cloud paths and quality depends on the model.

    Args:
        model: name of a locally pulled Ollama model, as shown by `ollama list`.
        input_dir: Folder holding the PDFs.
        output_dir: Folder the Markdown is written to.
        should_cancel: Checked before each page and each file, true stops the conversion.
        skip_pictures: Ask the model to leave out pictures with no text. It can ignore the
            request, and an OCR model never sees it.

    Returns:
        A summary of what was converted, suitable for showing to a caller.
    """
    # Checked here rather than at import time, so importing this module never kills the
    # calling process, and checked once up front instead of once per PDF.
    try:
        requests.get(f"{OLLAMA_HOST}/api/version", timeout=2).raise_for_status()
    except requests.exceptions.RequestException:
        return f"Error: Ollama not reachable at {OLLAMA_HOST}. Run `ollama serve` (or open the Ollama app)."

    return _convert_all(
        lambda pdf_path: _convert_pdf_local(pdf_path, model, should_cancel, skip_pictures),
        input_dir, output_dir, should_cancel,
    )


def _prompt_for_local_model() -> str:
    """Ask the user to pick one of the locally installed Ollama models. CLI entry point only,
    callers going through the web UI must pass a model instead of hitting this.

    There is no default: a blank or invalid answer asks again, so nobody starts a run on a
    model they didn't choose.
    """
    try:
        models = list_ollama_models()
    except requests.exceptions.RequestException:
        sys.exit(f"Could not reach Ollama at {OLLAMA_HOST}. Run `ollama serve` (or open the Ollama app).")

    if not models:
        sys.exit("No Ollama models installed. Pull one with `ollama pull <model>`.")

    print("Installed Ollama models:")
    for i, name in enumerate(models, start=1):
        print(f"  {i}) {name}")

    while True:
        choice = input("Select a model: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            return models[int(choice) - 1]
        print("Enter a number from the list above.")


def _prompt_for_provider() -> tuple[str, str]:
    """Ask the user to pick a model across all three provider sections. CLI entry point
    only, callers going through the web UI must pass a provider and model instead of
    hitting this.

    Returns (provider, model).
    """
    ollama_unreachable = False
    try:
        local_models = list_ollama_models()
    except requests.exceptions.RequestException:
        local_models = []
        ollama_unreachable = True

    entries: list[tuple[str, str]] = (
        [("openai", name) for name in OPENAI_MODELS]
        + [("anthropic", name) for name in ANTHROPIC_MODELS]
        + [("local", name) for name in local_models]
    )

    i = 1
    print("ChatGPT models:")
    for name in OPENAI_MODELS:
        print(f"  {i}) {name}")
        i += 1
    print("Anthropic models:")
    for name in ANTHROPIC_MODELS:
        print(f"  {i}) {_MODEL_DISPLAY_NAMES.get(name, name)}")
        i += 1
    print("Open Source models:")
    if local_models:
        for name in local_models:
            print(f"  {i}) {name}")
            i += 1
    else:
        print("  (Ollama not reachable)" if ollama_unreachable else "  (none installed)")

    while True:
        choice = input("Select a model: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(entries):
            return entries[int(choice) - 1]
        print("Enter a number from the list above.")


if __name__ == "__main__":
    # Usage: python backend/llm_pdf_md.py [openai|anthropic|local] [model]
    # With no arguments, shows a menu of ChatGPT/Anthropic/Open Source models to pick from.
    # For "local" with no model given, prompts interactively from installed Ollama models.
    # There is no default model: openai and anthropic exit with a usage message without one.
    if len(sys.argv) > 1:
        provider = sys.argv[1]
        chosen_model = sys.argv[2] if len(sys.argv) > 2 else None
    else:
        provider, chosen_model = _prompt_for_provider()

    if provider == "local":
        result = convert_pdf_to_markdown_local(chosen_model or _prompt_for_local_model())
    elif provider == "anthropic" and chosen_model:
        result = convert_pdf_to_markdown_anthropic(chosen_model)
    elif provider == "openai" and chosen_model:
        result = convert_pdf_to_markdown_openai(chosen_model)
    else:
        sys.exit("Usage: python backend/llm_pdf_md.py [openai|anthropic|local] [model] (openai and anthropic need a model)")

    if not result.startswith("Converted"):
        print(result)
