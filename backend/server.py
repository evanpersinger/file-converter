"""FastAPI backend for the web UI. Upload a file, pick a format, get the converted file back.

Each request runs in a scratch dir under .webui_jobs/ that the converters are handed as
arguments (see the `via_*` helpers). Their printed output goes to a per-job buffer (see
capture_output). Up to MAX_CONCURRENT_JOBS conversions run at once, and the job tables
live in this process, so keep one uvicorn worker.

Run: uv run uvicorn server:app --app-dir backend --reload --port 8019 --loop asyncio
(--loop asyncio is required for the OpenAI PDF conversion, everything else works either way.)
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import zipfile
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import AsyncIterator, Callable, Iterator
from urllib.parse import quote
from uuid import uuid4

import fitz
import magic
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

# Converter modules. Imported as plain top-level modules, which works because this
# file lives alongside them in backend/ and uvicorn is started with --app-dir backend.
import combine_files
import cost_estimate
import csv_json
import csv_md
import csv_xlsx
import docx_md
import docx_pdf
import docx_txt
import gif_pdf
import gif_png
import gif_svg
import heic_jpg
import heic_md
import heic_pdf
import heic_png
import html_md
import html_pdf
import html_svg
import image_md
import image_txt
import ipynb_pdf
import jpg_md
import jpg_pdf
import jpg_png
import jpg_svg
import jpg_txt
import jpg_webp
import json_csv
import json_toon
import llm_md
import llm_pdf_md
import md_docx
import md_html
import md_pdf
import md_toon
import mp4_md
import pdf_docx
import pdf_jpg
import pdf_md
import pdf_png
import pdf_toon
import pdf_txt
import platform_tools
import png_jpg
import png_pdf
import png_svg
import png_webp
import pptx_md
import pptx_pdf
import R_Rmd
import Rmd_pdf
import sql_pdf
import svg_pdf
import svg_png
import toon_json
import toon_md
import toon_pdf
import txt_pdf
import webp_jpg
import webp_pdf
import webp_png
import webp_svg
import xlsx_csv
import xlsx_md
import xlsx_pdf

BACKEND = Path(__file__).resolve().parent
REPO = BACKEND.parent
JOBS_ROOT = (REPO / ".webui_jobs").resolve()
# The largest file a conversion takes, and the most a combine takes across all its files.
# Video and PowerPoint get their own limits, since those files run much larger than the rest.
MAX_CONVERT_BYTES = 500 * 1024 * 1024  # 500 MB
MAX_COMBINE_BYTES = 500 * 1024 * 1024  # 500 MB
# The most the images sent along with one Markdown file take, across all of them, and the
# types LaTeX can draw straight from a file.
MAX_IMAGE_BYTES = 100 * 1024 * 1024  # 100 MB
IMAGE_EXTS = (".png", ".jpg", ".jpeg")
MAX_VIDEO_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB
MAX_PPTX_BYTES = 1536 * 1024 * 1024  # 1.5 GB
UPLOAD_CHUNK_BYTES = 1024 * 1024
# Room above the limits for the multipart framing and form fields around the files.
MULTIPART_OVERHEAD_BYTES = 1024 * 1024
STALE_JOB_SECONDS = 24 * 60 * 60
# Conversions that run at once. A job past this waits for a free slot (and shows as
# queued), since each one can hold a large file or a local model's pages in memory.
MAX_CONCURRENT_JOBS = 4

# The .env lives at the repo root, one level up from this file.
load_dotenv(REPO / ".env")

# One slot per conversion allowed to run at once.
_JOB_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)

# Output of the conversions currently running, by the job_id the UI sent with the request.
# /api/progress reads the percentage out of it.
_JOB_OUTPUT: dict[str, io.StringIO] = {}

# Cancel flags for the conversions currently running, by the same job_id.
# /api/convert/{job_id}/cancel sets one; a running job's should_cancel checks it.
_JOB_CANCEL: dict[str, threading.Event] = {}

# Jobs whose upload is staged and that are waiting on _JOB_SLOTS for a free slot.
# /api/progress reports them as queued.
_JOB_QUEUED: set[str] = set()


# Isolation primitives
@contextmanager
def job_workspace() -> Iterator[tuple[Path, Path, Path]]:
    """Yield a fresh (job_dir, input_dir, output_dir), deleted on exit no matter what.

    The dirs are resolved up front, so every converter sees the same absolute path
    whatever the OS does with symlinks (on macOS /tmp is a symlink to /private/tmp).
    """
    job_dir = (JOBS_ROOT / uuid4().hex).resolve()
    job_in, job_out = job_dir / "input", job_dir / "output"
    job_in.mkdir(parents=True)
    job_out.mkdir(parents=True)
    try:
        yield job_dir, job_in, job_out
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


class _StreamedFile(FileResponse):
    """A file sent from disk in chunks, then cleaned up.

    `cleanup` runs once the response is sent, or when sending fails (the browser went
    away), so the job dir holding the file is never left behind.
    """

    def __init__(self, path: Path, cleanup: Callable[[], None], **kwargs) -> None:
        super().__init__(path, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self._cleanup)


def _remove_stale_jobs() -> None:
    """Delete scratch dirs that a killed server never got to clean up.

    Only dirs older than STALE_JOB_SECONDS go. Another process can share this folder (the
    test suite starts the app too), and it must not pull the dir out from under a
    conversion that is still running.
    """
    if not JOBS_ROOT.is_dir():
        return
    cutoff = time.time() - STALE_JOB_SECONDS
    for job_dir in JOBS_ROOT.iterdir():
        if job_dir.is_dir() and job_dir.stat().st_mtime < cutoff:
            shutil.rmtree(job_dir, ignore_errors=True)


@contextmanager
def tracked(job_id: str | None, output: io.StringIO) -> Iterator[threading.Event]:
    """Expose `output` to /api/progress and a cancel flag to /api/convert/{job_id}/cancel,
    both under `job_id`, for as long as the job runs. Yields the cancel event."""
    cancel_event = threading.Event()
    if job_id:
        _JOB_OUTPUT[job_id] = output
        _JOB_CANCEL[job_id] = cancel_event
    try:
        yield cancel_event
    finally:
        if job_id:
            _JOB_OUTPUT.pop(job_id, None)
            _JOB_CANCEL.pop(job_id, None)


# The buffer the current job's prints go to, None outside a job.
_capture_target: ContextVar[io.StringIO | None] = ContextVar("capture_target", default=None)
_capture_guard = threading.Lock()
_capture_jobs = 0
_original_streams: tuple = ()


class _RoutedStream:
    """Stands in for sys.stdout / sys.stderr while jobs run. A write goes to the buffer of
    the job that made it, or to the real stream when it came from outside any job."""

    def __init__(self, real) -> None:
        self._real = real

    def write(self, text: str) -> int:
        target = _capture_target.get()
        return (self._real if target is None else target).write(text)

    def flush(self) -> None:
        target = _capture_target.get()
        (self._real if target is None else target).flush()

    def __getattr__(self, name: str):
        return getattr(self._real, name)


@contextmanager
def capture_output(buffer: io.StringIO) -> Iterator[None]:
    """Send what the code inside prints (stdout and stderr) to `buffer`, for this job only.

    redirect_stdout swaps sys.stdout for the whole process, so two jobs at once would mix
    their output. Instead the routing stream is installed while any job is inside this
    block and the originals are put back when the last one leaves.
    """
    global _capture_jobs, _original_streams
    with _capture_guard:
        if _capture_jobs == 0:
            _original_streams = (sys.stdout, sys.stderr)
            sys.stdout, sys.stderr = _RoutedStream(sys.stdout), _RoutedStream(sys.stderr)
        _capture_jobs += 1
    token = _capture_target.set(buffer)
    try:
        yield
    finally:
        _capture_target.reset(token)
        with _capture_guard:
            _capture_jobs -= 1
            if _capture_jobs == 0:
                sys.stdout, sys.stderr = _original_streams


# The ways a converter is handed the job's folders. Each returns an
# `invoke(job_in, job_out, staged, ...)`. `call` receives the absolute path of the
# staged upload.

def via_model_params(call: Callable):
    """The LLM conversions: the converter takes input_dir / output_dir / should_cancel
    arguments, and the user picks the model. `call` receives the staged path, the model
    name, the job's folders and the cancel check, then any options the conversion takes.

    The OpenAI path in llm_pdf_md only imports vision_parse when it runs, so a uvloop event
    loop breaks that one conversion at call time instead of at server startup. Run with
    `--loop asyncio` for it to work.
    """
    def invoke(
        job_in: Path, job_out: Path, staged: Path, model: str,
        should_cancel: Callable[[], bool], *options,
    ):
        return call(staged, model, job_in, job_out, should_cancel, *options)
    return invoke


def via_params(call: Callable):
    """Converter accepts input_dir / output_dir arguments. This is how every converter
    is called that takes no model and can't be cancelled.
    """
    def invoke(job_in: Path, job_out: Path, staged: Path):
        return call(staged, job_in, job_out)
    return invoke


def via_chain(first: Callable, second: Callable):
    """Two converters run back to back, `first` writing into a folder `second` reads from.

    Only for chains checked to keep the content intact (CONVERSIONS.md lists the bad ones).
    Each step is called like a via_params lambda: (file, input_dir, output_dir). When
    `first` writes nothing, its own message is returned, not `second`'s "No files found".
    """
    def invoke(job_in: Path, job_out: Path, staged: Path):
        middle = job_out.parent / "middle"
        result = first(staged, job_in, middle)
        made = sorted(middle.glob("*"))
        if not made:
            return result
        return second(made[0], middle, job_out)
    return invoke


def via_cancel_params(call: Callable):
    """`via_params` for a converter that also takes the job's cancel check. Its Conversion
    needs `takes_cancel=True`.
    """
    def invoke(
        job_in: Path, job_out: Path, staged: Path,
        should_cancel: Callable[[], bool],
    ):
        return call(staged, job_in, job_out, should_cancel)
    return invoke


# System dependency probes


def _ollama_reachable() -> bool:
    try:
        llm_pdf_md.list_ollama_models()
    except requests.exceptions.RequestException:
        return False
    return True


DEPS: dict[str, Callable[[], bool]] = {
    "tesseract": lambda: bool(which("tesseract")),
    "pandoc": lambda: bool(which("pandoc")),
    "latex": lambda: bool(which("xelatex") or which("pdflatex")),
    "libreoffice": lambda: bool(platform_tools.find_libreoffice_path()),
    "chrome": lambda: Path(html_svg.CHROME_PATH).exists(),
    "openai_key": lambda: bool(os.environ.get("OPENAI_API_KEY")),
    "anthropic_key": lambda: bool(os.environ.get("ANTHROPIC_API_KEY")),
    "ollama": _ollama_reachable,
}

DEP_LABELS = {
    "tesseract": ("Tesseract OCR is not installed", platform_tools.install_hint("tesseract")),
    "pandoc": ("Pandoc is not installed", platform_tools.install_hint("pandoc")),
    "latex": ("No LaTeX engine found", platform_tools.install_hint("latex")),
    "libreoffice": ("LibreOffice is not installed", platform_tools.install_hint("libreoffice")),
    "chrome": ("Google Chrome is not installed", platform_tools.install_hint("chrome")),
    "openai_key": ("OPENAI_API_KEY is not set", "add OPENAI_API_KEY to the .env file"),
    "anthropic_key": ("ANTHROPIC_API_KEY is not set", "add ANTHROPIC_API_KEY to the .env file"),
    "ollama": ("Ollama is not running", "open the Ollama app or run `ollama serve`"),
}


def missing_deps(requires: tuple[str, ...]) -> list[str]:
    return [dep for dep in requires if not DEPS[dep]()]


# Extension verification
# Only formats libmagic identifies with certainty belong here. The text formats
# (.md, .txt, .sql, .R, .Rmd) all sniff as text/plain and cannot be told apart, and
# .ipynb is indistinguishable from any other JSON. Their absence is the point: no
# entry means no claim, which means they can never raise a false alarm.
MIME_TO_EXT: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/tiff": ".tiff",
    "image/bmp": ".bmp",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heic",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
}


def sniff_mismatch(path: Path) -> dict | None:
    """Compare a file's real type against the extension in its name.

    Returns None when there is nothing to report: either the two agree, or libmagic
    could not pin the contents down. Only definitive contradictions are reported.

    Uses from_file rather than from_buffer deliberately. Buffer sniffing cannot
    resolve these formats even when handed the entire file: ZIP-based documents
    (docx/xlsx/pptx) come back as a bare "application/zip", and heic/webp/bmp come
    back as "application/octet-stream".
    """
    sniffed = magic.from_file(str(path), mime=True)
    real_ext = MIME_TO_EXT.get(sniffed)
    # canonical_suffix folds alternate spellings together, so a .jpeg holding JPEG
    # bytes is not reported as a mismatch against ".jpg".
    if real_ext is None or real_ext == combine_files.canonical_suffix(path):
        return None
    return {"named": path.suffix.lower(), "actual": real_ext}


# Conversion registry
@dataclass(frozen=True)
class Conversion:
    source_exts: tuple[str, ...]
    target_id: str
    label: str
    target_ext: str
    invoke: Callable
    requires: tuple[str, ...] = ()
    note: str | None = None
    # A short sentence shown under the conversion's button in the LLM tab, saying what its
    # Markdown format is for. One route per script needs it, the UI shares it across the rest.
    caption: str | None = None
    # True when the user picks a model to run this with. `invoke` then also takes it.
    takes_model: bool = False
    # The models the user may pick for a cloud conversion. Empty for the local one, whose
    # models are whatever Ollama has downloaded.
    model_names: tuple[str, ...] = ()
    # Which part of the UI owns this conversion. None means the regular "Convert to" list,
    # "llm" the Converter (LLM) tab.
    group: str | None = None
    # What the user picks in the LLM tab: which Markdown format ("Typed PDF", "Handwriting")
    # and which provider runs it ("local", "openai", "anthropic"). The UI finds the
    # conversion for a pair of picks by matching these two.
    script: str | None = None
    provider: str | None = None
    # True for a conversion that takes uploads up to MAX_VIDEO_BYTES instead of
    # MAX_CONVERT_BYTES. A flag rather than a number, so the limit is read when a request
    # comes in and not frozen into the registry.
    large_upload: bool = False
    # The same for MAX_PPTX_BYTES.
    pptx_upload: bool = False
    # True for a conversion whose input links to images (IMAGE_EXTS), which are uploaded with
    # it and staged next to it so the links resolve.
    takes_images: bool = False
    # True for a conversion the user can tell to leave out pictures with no text.
    takes_skip_pictures: bool = False
    # True for a conversion with no model whose `invoke` still takes the cancel check, so it
    # can stop early. The ones that take a model always get it.
    takes_cancel: bool = False


def _upload_limit(conv: Conversion) -> int:
    if conv.large_upload:
        return MAX_VIDEO_BYTES
    return MAX_PPTX_BYTES if conv.pptx_upload else MAX_CONVERT_BYTES


def _size_label(size: int) -> str:
    """A limit as it reads in a message: whole gigabytes as GB, anything else as MB."""
    gigabytes, remainder = divmod(size, 1024**3)
    return f"{gigabytes} GB" if gigabytes and not remainder else f"{size // (1024 * 1024)} MB"


IMAGE_ONLY_OCR = (".png", ".gif", ".bmp", ".tiff", ".webp")

# The models the UI offers for each cloud provider. One place, shared by the routes below
# (which refuse any other model) and by /api/cloud-models (which lists them).
CLOUD_MODELS = {
    "openai": tuple(llm_pdf_md.OPENAI_MODELS),
    "anthropic": tuple(llm_pdf_md.ANTHROPIC_MODELS),
}

REGISTRY: list[Conversion] = [
    # --- spreadsheets / data -------------------------------------------------
    Conversion((".csv",), "csv->md", "Markdown", ".md",
               via_params(lambda s, i, o: csv_md.convert_csv_to_markdown(i, o))),
    Conversion((".csv",), "csv->xlsx", "Excel", ".xlsx",
               via_params(lambda s, i, o: csv_xlsx.convert_csv_to_xlsx(i, o))),
    Conversion((".csv",), "csv->json", "JSON", ".json",
               via_params(lambda s, i, o: csv_json.convert_csv_to_json(i, o))),
    Conversion((".xlsx",), "xlsx->csv", "CSV", ".csv",
               via_params(lambda s, i, o: xlsx_csv.convert_xlsx_to_csv(i, o)),
               note="One CSV per sheet. Multi-sheet workbooks come back as a zip"),
    Conversion((".xlsx",), "xlsx->md", "Markdown", ".md",
               via_params(lambda s, i, o: xlsx_md.convert_xlsx_to_markdown(i, o))),
    Conversion((".xlsx",), "xlsx->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: xlsx_pdf.convert_xlsx_to_pdf(i, o)),
               requires=("libreoffice",),
               note="One page per sheet, as large as the sheet needs"),
    Conversion((".json",), "json->csv", "CSV", ".csv",
               via_params(lambda s, i, o: json_csv.convert_json_to_csv(i, o))),
    Conversion((".json",), "json->xlsx", "Excel", ".xlsx",
               via_chain(lambda s, i, o: json_csv.convert_json_to_csv(i, o),
                         lambda s, i, o: csv_xlsx.convert_csv_to_xlsx(i, o))),
    Conversion((".json",), "json->toon", "TOON", ".toon",
               via_params(lambda s, i, o: json_toon.convert_json_to_toon(i, o))),
    Conversion((".toon",), "toon->json", "JSON", ".json",
               via_params(lambda s, i, o: toon_json.convert_toon_to_json(i, o))),
    Conversion((".toon",), "toon->md", "Markdown", ".md",
               via_params(lambda s, i, o: toon_md.convert_toon_to_markdown(i, o))),
    Conversion((".toon",), "toon->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: toon_pdf.convert_toon_to_pdf(i, o)),
               note="Latin text only. Other scripts (Chinese, emoji) fail instead of drawing boxes"),

    # --- PDF -----------------------------------------------------------------
    Conversion((".pdf",), "pdf->md", "Markdown", ".md",
               via_cancel_params(lambda s, i, o, cancel: pdf_md.convert_pdf_to_markdown(i, o, cancel)),
               requires=("tesseract",), takes_cancel=True),
    # Second on purpose: the UI makes the first route per format the default.
    Conversion((".pdf",), "pdf->md-liteparse", "Use LiteParse", ".md",
               via_cancel_params(lambda s, i, o, cancel: pdf_md.convert_pdf_to_markdown(
                   i, o, cancel, use_liteparse=True)),
               requires=("tesseract",), takes_cancel=True),
    Conversion((".pdf",), "pdf->txt", "TXT", ".txt",
               via_cancel_params(lambda s, i, o, cancel: pdf_txt.convert_pdf_to_txt(i, o, cancel)),
               requires=("tesseract",), takes_cancel=True),
    Conversion((".pdf",), "pdf->docx", "DOCX", ".docx",
               via_params(lambda s, i, o: pdf_docx.convert_pdf_to_docx(i, o)),
               note="Keeps the layout. Scanned PDFs are not read with OCR"),
    Conversion((".pdf",), "pdf->png", "PNG", ".png",
               via_params(lambda s, i, o: pdf_png.convert_pdf_to_png(i, o)),
               note="One PNG per page. Multi-page PDFs come back as a zip"),
    Conversion((".pdf",), "pdf->jpg", "JPG", ".jpg",
               via_params(lambda s, i, o: pdf_jpg.convert_pdf_to_jpg(i, o)),
               note="One JPG per page. Multi-page PDFs come back as a zip"),
    Conversion((".pdf",), "pdf->toon", "TOON", ".toon",
               via_params(lambda s, i, o: pdf_toon.convert_pdf_to_toon(i, o)),
               note="Converts ruled tables with two or more columns. Scanned PDFs and PDFs with no table fail"),
    # The LLM conversions: two scripts (typed PDFs, handwriting) times three providers.
    # Local first within each script, so the free route is the one listed first.
    Conversion((".pdf",), "pdf->md-local", "Markdown (Open Source model, free)", ".md",
               via_model_params(lambda s, model, i, o, cancel, skip_pictures: (
                   llm_pdf_md.convert_pdf_to_markdown_local(model, i, o, cancel, skip_pictures))),
               requires=("ollama",), takes_model=True, takes_skip_pictures=True, group="llm",
               script="Typed PDF", provider="local",
               caption="Used for regular PDFs",
               note="Runs on your machine through Ollama. Free, but slow, and the model has to be downloaded first"),
    Conversion((".pdf",), "pdf->md-ai", "Markdown (LLM: OpenAI, costs money)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   llm_pdf_md.convert_pdf_to_markdown_openai(model, i, o, cancel))),
               requires=("openai_key",), takes_model=True,
               model_names=CLOUD_MODELS["openai"], group="llm",
               script="Typed PDF", provider="openai",
               note="Sends the PDF to OpenAI's Vision API. Slower, and it bills your key"),
    Conversion((".pdf",), "pdf->md-claude", "Markdown (LLM: Claude, costs money)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   llm_pdf_md.convert_pdf_to_markdown_anthropic(model, i, o, cancel))),
               requires=("anthropic_key",), takes_model=True,
               model_names=CLOUD_MODELS["anthropic"], group="llm",
               script="Typed PDF", provider="anthropic",
               note="Sends the PDF to Anthropic's Claude. Slower, and it bills your key"),
    # llm_md takes more than PDFs: it reads handwriting from JPGs and PDFs.
    Conversion((".jpg", ".jpeg", ".pdf"), "handwriting->md", "Markdown (handwriting, Open Source model, free)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   llm_md.convert_handwriting_to_markdown_local(model, i, o, cancel))),
               requires=("ollama",), takes_model=True, group="llm",
               script="Handwriting", provider="local",
               caption="Used for pictures of handwriting",
               note="Runs on your machine through Ollama. Free, but slow, and the model has to be downloaded first"),
    Conversion((".jpg", ".jpeg", ".pdf"), "handwriting->md-ai", "Markdown (handwriting, OpenAI, costs money)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   llm_md.convert_handwriting_to_markdown_openai(model, i, o, cancel))),
               requires=("openai_key",), takes_model=True,
               model_names=CLOUD_MODELS["openai"], group="llm",
               script="Handwriting", provider="openai",
               note="Sends the file to OpenAI's Vision API. Slower, and it bills your key"),
    Conversion((".jpg", ".jpeg", ".pdf"), "handwriting->md-claude", "Markdown (handwriting, Claude, costs money)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   llm_md.convert_handwriting_to_markdown_anthropic(model, i, o, cancel))),
               requires=("anthropic_key",), takes_model=True,
               model_names=CLOUD_MODELS["anthropic"], group="llm",
               script="Handwriting", provider="anthropic",
               note="Sends the file to Anthropic's Claude. Slower, and it bills your key"),
    # Video and audio: Whisper for what is said, Tesseract for a video's screen. Local only,
    # so one provider.
    Conversion((".mp4", *mp4_md.AUDIO_EXTS), "mp4->md", "Markdown (video or audio, Whisper, free)", ".md",
               via_model_params(lambda s, model, i, o, cancel: (
                   mp4_md.convert_mp4_to_markdown(model, i, o, cancel))),
               requires=("tesseract",), takes_model=True, large_upload=True,
               model_names=mp4_md.WHISPER_MODELS, group="llm",
               script="Video / Audio", provider="whisper",
               caption="Used for converting video and audio files to md text",
               note="Runs on your machine. Free, but slow, and a model downloads the first time it is used"),

    # --- office --------------------------------------------------------------
    Conversion((".pptx", ".ppt"), "pptx->md", "Markdown", ".md",
               via_params(lambda s, i, o: pptx_md.convert_pptx_to_markdown(i, o)),
               pptx_upload=True,
               note="An old .ppt needs LibreOffice installed, a .pptx does not"),
    Conversion((".pptx", ".ppt"), "pptx->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: pptx_pdf.convert_pptx_to_pdf(i, o)),
               requires=("libreoffice",), pptx_upload=True),
    Conversion((".docx",), "docx->md", "Markdown", ".md",
               via_params(lambda s, i, o: docx_md.convert_docx_to_markdown(i, o)),
               requires=("pandoc",),
               note="Documents with images come back as a zip, with the images in a folder"),
    Conversion((".docx",), "docx->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: docx_pdf.convert_docx_to_pdf(i, o)),
               requires=("libreoffice",)),
    Conversion((".docx",), "docx->txt", "TXT", ".txt",
               via_params(lambda s, i, o: docx_txt.convert_docx_to_text(i, o)),
               requires=("pandoc",)),

    # --- images --------------------------------------------------------------
    Conversion((".heic",), "heic->jpg", "JPG", ".jpg",
               via_params(lambda s, i, o: heic_jpg.convert_heic_to_jpg(i, o))),
    Conversion((".heic",), "heic->png", "PNG", ".png",
               via_params(lambda s, i, o: heic_png.convert_heic_to_png(i, o))),
    Conversion((".heic",), "heic->md", "Markdown", ".md",
               via_params(lambda s, i, o: heic_md.convert_heic_to_markdown(i, o)),
               requires=("tesseract",)),
    Conversion((".heic",), "heic->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: heic_pdf.convert_heic_to_pdf(i, o))),
    Conversion((".jpg", ".jpeg"), "jpg->md", "Markdown", ".md",
               via_params(lambda s, i, o: jpg_md.convert_jpg_to_markdown(i, o)),
               requires=("tesseract",)),
    Conversion((".jpg", ".jpeg"), "jpg->txt", "Text", ".txt",
               via_params(lambda s, i, o: jpg_txt.convert_jpg_to_txt(i, o)),
               requires=("tesseract",)),
    Conversion((".jpg", ".jpeg"), "jpg->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: jpg_pdf.convert_jpg_to_pdf(i, o))),
    Conversion((".jpg", ".jpeg"), "jpg->png", "PNG", ".png",
               via_params(lambda s, i, o: jpg_png.convert_jpg_to_png(i, o))),
    Conversion((".jpg", ".jpeg"), "jpg->svg", "SVG", ".svg",
               via_params(lambda s, i, o: jpg_svg.convert_jpg_to_svg(i, o))),
    Conversion((".jpg", ".jpeg"), "jpg->webp", "WEBP", ".webp",
               via_params(lambda s, i, o: jpg_webp.convert_jpg_to_webp(i, o))),
    Conversion((".png",), "png->jpg", "JPG", ".jpg",
               via_params(lambda s, i, o: png_jpg.convert_png_to_jpg(i, o))),
    Conversion((".png",), "png->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: png_pdf.convert_png_to_pdf(i, o))),
    Conversion((".png",), "png->svg", "SVG", ".svg",
               via_params(lambda s, i, o: png_svg.convert_png_to_svg(i, o))),
    Conversion((".png",), "png->webp", "WEBP", ".webp",
               via_params(lambda s, i, o: png_webp.convert_png_to_webp(i, o))),
    Conversion((".webp",), "webp->jpg", "JPG", ".jpg",
               via_params(lambda s, i, o: webp_jpg.convert_webp_to_jpg(i, o))),
    Conversion((".webp",), "webp->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: webp_pdf.convert_webp_to_pdf(i, o))),
    Conversion((".webp",), "webp->png", "PNG", ".png",
               via_params(lambda s, i, o: webp_png.convert_webp_to_png(i, o))),
    Conversion((".webp",), "webp->svg", "SVG", ".svg",
               via_params(lambda s, i, o: webp_svg.convert_webp_to_svg(i, o))),
    Conversion((".gif",), "gif->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: gif_pdf.convert_gif_to_pdf(i, o))),
    Conversion((".gif",), "gif->png", "PNG", ".png",
               via_params(lambda s, i, o: gif_png.convert_gif_to_png(i, o))),
    Conversion((".gif",), "gif->svg", "SVG", ".svg",
               via_params(lambda s, i, o: gif_svg.convert_gif_to_svg(i, o))),
    Conversion((".svg",), "svg->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: svg_pdf.convert_svg_to_pdf(i, o)),
               requires=("chrome",)),
    Conversion((".svg",), "svg->png", "PNG", ".png",
               via_params(lambda s, i, o: svg_png.convert_svg_to_png(i, o)),
               requires=("chrome",)),

    # image_txt is the only OCR route for these formats (jpg/jpeg are served by jpg_txt,
    # so registering image_txt for them too would just be a duplicate "Text" option).
    Conversion(IMAGE_ONLY_OCR, "img->txt", "Text", ".txt",
               via_params(lambda s, i, o: image_txt.convert_images_to_text(
                   input_dir=i, output_dir=o)),
               requires=("tesseract",)),
    Conversion(IMAGE_ONLY_OCR, "img->txt-tables", "Text (tables/layout)", ".txt",
               via_params(lambda s, i, o: image_txt.convert_images_to_text(
                   structured=True, input_dir=i, output_dir=o)),
               requires=("tesseract",),
               note="Slower. Uses table detection, better for grids and columns"),
    Conversion(IMAGE_ONLY_OCR, "img->md", "Markdown", ".md",
               via_params(lambda s, i, o: image_md.convert_image_to_markdown(i, o)),
               requires=("tesseract",)),

    # --- text / markup / code ------------------------------------------------
    Conversion((".md",), "md->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: md_pdf.convert_md_to_pdf(
                   str(s), None, input_dir=i, output_dir=o)),
               requires=("pandoc", "latex"), takes_images=True),
    Conversion((".md",), "md->docx", "DOCX", ".docx",
               via_params(lambda s, i, o: md_docx.convert_markdown_to_docx(i, o)),
               requires=("pandoc",), takes_images=True),
    Conversion((".md",), "md->html", "HTML", ".html",
               via_params(lambda s, i, o: md_html.convert_markdown_to_html(i, o)),
               requires=("pandoc",)),
    Conversion((".md",), "md->toon", "TOON", ".toon",
               via_params(lambda s, i, o: md_toon.convert_markdown_to_toon(i, o)),
               note="Converts the tables only, each keyed by the heading above it. A file with no table fails"),
    Conversion((".txt",), "txt->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: txt_pdf.convert_txt_to_pdf(
                   str(s), None, input_dir=i, output_dir=o))),
    Conversion((".html", ".htm"), "html->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: html_pdf.convert_html_to_pdf(
                   str(s), None, input_dir=i, output_dir=o)),
               requires=("chrome",)),
    Conversion((".html", ".htm"), "html->svg", "SVG", ".svg",
               via_params(lambda s, i, o: html_svg.convert_html_to_svg(i, o)),
               requires=("chrome",)),
    Conversion((".html", ".htm"), "html->md", "Markdown", ".md",
               via_params(lambda s, i, o: html_md.convert_html_to_markdown(i, o)),
               requires=("pandoc",)),
    Conversion((".sql",), "sql->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: sql_pdf.create_pdf_from_sql(s, o / f"{s.stem}.pdf"))),
    Conversion((".ipynb",), "ipynb->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: ipynb_pdf.convert_notebook_to_pdf(
                   str(s), None, input_dir=i, output_dir=o)),
               requires=("latex",)),

    # --- R -------------------------------------------------------------------
    Conversion((".r",), "r->rmd", "R Markdown", ".Rmd",
               via_params(lambda s, i, o: R_Rmd.convert_r_to_rmd(
                   str(s), None, input_dir=str(i), output_dir=str(o)))),
    Conversion((".r",), "r->pdf", "PDF", ".pdf",
               via_chain(lambda s, i, o: R_Rmd.convert_r_to_rmd(
                             str(s), None, input_dir=str(i), output_dir=str(o)),
                         lambda s, i, o: Rmd_pdf.convert_rmd_to_pdf(
                             str(s), None, input_dir=str(i), output_dir=str(o))),
               requires=("pandoc", "latex"),
               note="Runs the script, so its output and plots land in the PDF"),
    Conversion((".rmd",), "rmd->pdf", "PDF", ".pdf",
               via_params(lambda s, i, o: Rmd_pdf.convert_rmd_to_pdf(
                   str(s), None, input_dir=str(i), output_dir=str(o))),
               requires=("pandoc",)),
]

# combine_files is not here on purpose: it takes 2+ files, which is not the
# one-file-in/one-file-out shape of a Conversion, so it has its own endpoint.
# The via_chain entries are the only multi-hop ones, each checked by hand, so none of the
# bad flows in CONVERSIONS.md is reachable in a single click. Combining is the near miss:
# stacking images produces the tall image the second flow warns about, and re-uploading
# it finishes the chain.

BY_TARGET_ID = {c.target_id: c for c in REGISTRY}

# Every distinct output format, for the button grid in the UI. Derived from the
# registry, so a new converter with a new target extension gets a button for free.
ALL_FORMATS = [
    {"ext": ext, "name": ext.lstrip(".").upper()}
    for ext in sorted({c.target_ext for c in REGISTRY}, key=str.lower)
]


# App
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _remove_stale_jobs()
    yield


app = FastAPI(title="File Converter", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/formats")
def formats() -> dict:
    """Source extension -> available targets, plus what's unavailable and why.

    Probed live rather than cached at import, so installing Tesseract and reloading
    the page is enough to make OCR targets appear.

    Both maps carry the target extension, since the UI groups conversions into one
    button per output format and needs it to know which button an entry belongs to. The
    LLM column is the exception: one button per conversion, told apart by its caption.
    """
    by_extension: dict[str, list[dict]] = {}
    unavailable: dict[str, list[dict]] = {}

    for conv in REGISTRY:
        missing = missing_deps(conv.requires)
        for ext in conv.source_exts:
            entry = {
                "id": conv.target_id,
                "label": conv.label,
                "ext": conv.target_ext,
                "group": conv.group,
                "script": conv.script,
                "provider": conv.provider,
            }
            if conv.caption:
                entry["caption"] = conv.caption
            if conv.takes_images:
                entry["takesImages"] = True
            if conv.takes_skip_pictures:
                entry["takesSkipPictures"] = True
            if missing:
                reason, hint = DEP_LABELS[missing[0]]
                unavailable.setdefault(ext, []).append({**entry, "reason": reason, "hint": hint})
            else:
                if conv.note:
                    entry["note"] = conv.note
                by_extension.setdefault(ext, []).append(entry)

    return {
        "allFormats": ALL_FORMATS,
        "byExtension": by_extension,
        "unavailable": unavailable,
    }


@app.get("/api/local-models")
def local_models() -> dict:
    """Ollama models the UI can offer: only the curated vision models, downloaded or not
    (so a missing one can say how to get it). Other installed models are left out, add
    one to `OLLAMA_MODELS` to offer it. Sorted weakest to strongest by the size in the
    tag, models with no size last.

    Empty when Ollama isn't reachable, /api/formats already carries the reason.
    """
    try:
        installed = llm_pdf_md.list_ollama_models()
    except requests.exceptions.RequestException:
        return {"models": []}

    models = [{"name": name, "installed": name in installed} for name in llm_pdf_md.OLLAMA_MODELS]
    return {"models": sorted(models, key=lambda m: (llm_pdf_md.model_size(m["name"]), m["name"]))}


@app.get("/api/speech-models")
def speech_models() -> dict:
    """The Whisper sizes the UI offers for video, smallest first. They download the first
    time one is used, so unlike /api/local-models there is no installed flag to report."""
    return {"models": list(mp4_md.WHISPER_MODELS)}


@app.get("/api/cloud-models")
def cloud_models() -> dict:
    """The fixed models each cloud provider offers, for the picker in the LLM tab.

    A provider whose API key is missing still lists its models, with the reason and hint, so
    the UI can grey them out and say why, the same way /api/formats does for a route.
    """
    key_deps = {"openai": "openai_key", "anthropic": "anthropic_key"}
    result: dict[str, dict] = {}
    for provider, models in CLOUD_MODELS.items():
        entry: dict = {"models": list(models)}
        if missing_deps((key_deps[provider],)):
            entry["reason"], entry["hint"] = DEP_LABELS[key_deps[provider]]
        result[provider] = entry
    return result


def _error(message: str, hint: str | None = None, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message, "hint": hint}, status_code=status)


class RejectOversizeBody:
    """Refuse a POST whose declared Content-Length is over the upload limit.

    Runs before the multipart parser, which would otherwise write the whole body to a
    temp file before any handler could object. The body is read and discarded before the
    413 goes out, because answering while the client is still sending makes proxies and
    browsers report a dropped connection (a bare 502) instead of the message. A client
    that declares no Content-Length (chunked) gets past this, and is still stopped by
    _stage_upload once it sends too much.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            if scope["path"] == "/api/combine":
                limit = MAX_COMBINE_BYTES
            elif scope["path"] == "/api/convert":
                # Which conversion this is sits in the form, which is not read yet. The most
                # any of them takes gets through, and the handler holds it to its own limit.
                limit = max(MAX_CONVERT_BYTES, MAX_VIDEO_BYTES)
            else:
                limit = MAX_CONVERT_BYTES
            declared = dict(scope["headers"]).get(b"content-length", b"")
            if declared.isdigit() and int(declared) > limit + MULTIPART_OVERHEAD_BYTES:
                while (await receive()).get("more_body"):
                    pass
                response = _error(
                    f"The upload is larger than the {_size_label(limit)} limit.",
                    status=413,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(RejectOversizeBody)


# Names the backend answers to. "testserver" is the host FastAPI's TestClient sends.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "testserver"}


def _hostname(value: str) -> str:
    """`value` (a Host header, or the host part of an Origin) without its port, lowercased."""
    value = value.strip().lower()
    if value.startswith("["):  # IPv6 literal, like [::1]:8019
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _is_local_origin(origin: str) -> bool:
    scheme, sep, rest = origin.partition("://")
    return bool(sep) and scheme in ("http", "https") and _hostname(rest) in LOCAL_HOSTS


class RejectNonLocalRequests:
    """Refuse requests that did not come from the UI on this machine.

    The backend has no login, so without this any website open in the browser could POST a
    file to http://localhost:8019/api/convert: browsers send a cross-site multipart form
    without asking first. The page can't read the reply, but the conversion still runs
    (R chunks in an .Rmd, a paid LLM route on the user's API key). Two checks:

    - Host must be a local name. A DNS rebinding page reaches the server under its own
      domain, so its Host header gives it away.
    - Origin, when the browser sends one, must be a local page. The Vite dev server
      forwards the UI's own http://localhost:3004, so the UI is unaffected. curl and the
      scripts send no Origin and are let through.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            host = headers.get(b"host", b"").decode("latin-1")
            origin = headers.get(b"origin", b"").decode("latin-1")
            if _hostname(host) not in LOCAL_HOSTS or (origin and not _is_local_origin(origin)):
                response = _error(
                    "This backend only answers requests from the web UI on this computer.",
                    "Open the UI at http://localhost:3004 (http://localhost:8023 in Docker).",
                    status=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# Added last so it runs first, before an oversize body is read.
app.add_middleware(RejectNonLocalRequests)


def _content_disposition(filename: str) -> str:
    """The download header for `filename`, which can hold any character the upload did.

    Header values go out as latin-1, so a name with anything outside it (the narrow
    no-break space in a macOS screenshot name, Japanese) would crash the response. The
    plain `filename` is an ASCII fallback, with those characters as `_` and quotes escaped,
    and `filename*` (RFC 5987) carries the real name percent-encoded for the clients that
    read it.
    """
    fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace("\\", "\\\\").replace('"', '\\"')
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _model_problem(conv: Conversion, model: str | None) -> JSONResponse | None:
    """The error to send back if `model` can't be used for `conv`, or None if it can.

    There is no default model: a request without one is refused, so nothing runs (or bills)
    on a model nobody chose.
    """
    if not model:
        return _error("Pick a model to convert with.")

    if conv.model_names:
        if model not in conv.model_names:
            return _error(
                f"'{model}' is not a model this conversion can use.",
                f"Pick one of: {', '.join(conv.model_names)}",
            )
        return None

    try:
        installed = llm_pdf_md.list_ollama_models()
    except requests.exceptions.RequestException:
        reason, hint = DEP_LABELS["ollama"]
        return _error(f"Cannot run this conversion. {reason}.", hint)

    if model not in installed:
        return _error(
            f"The model '{model}' is not downloaded.",
            f"Run `ollama pull {model}` in a terminal, then try again.",
        )
    return None


_PAGE_PROGRESS = re.compile(r"Converting (?:page \d+/\d+|video) \((\d+)%\)")

_SKIPPED_PAGE = re.compile(r"Skipping page (\d+)/(\d+), failed to convert: (.*)")
_CANCELLED_AT = re.compile(r"Cancelled after page (\d+)/(\d+)")
_PAGES_SUCCEEDED = re.compile(r"Converted .+ \((\d+)/(\d+) pages succeeded\)")
_MODEL_NOTE = re.compile(r"Model note(?: \(page (\d+)\))?: (.*)")
# Printed by md_pdf when the Markdown links images that were not added.
_MISSING_IMAGES = re.compile(
    r"Warning: the PDF shows a description instead of these images, they were not added: (.*)"
)
_MISSING_GLYPHS = re.compile(r"Warning: \d+ character\(s\) can't be drawn ")

# Longest a single reason can be in the log, so a huge exception message can't blow past
# the size limit on a response header.
_LOG_LINE_MAX = 200


def _plain_log(output: str) -> list[str]:
    """The lines of a converter's printed output that tell the user what happened to their
    file, reworded as plain sentences: which pages failed and why, how many pages made it,
    where a cancel or an output limit stopped it, any note the model left about its
    transcription, and any missing images or characters. Progress updates are shown
    separately in the progress bar."""
    lines = []
    for raw in re.split(r"[\r\n]+", output):
        # Checked first and anchored to the line start, so a note that happens to quote one
        # of the other patterns isn't read as that line.
        if match := _MODEL_NOTE.match(raw):
            where = f" on page {match[1]}" if match[1] else ""
            lines.append(f"Model note{where}: {match[2][:_LOG_LINE_MAX]}")
        elif _MISSING_GLYPHS.match(raw):
            lines.append(raw[:_LOG_LINE_MAX])
        elif match := _SKIPPED_PAGE.search(raw):
            reason = match[3][:_LOG_LINE_MAX]
            lines.append(f"Page {match[1]} of {match[2]} could not be converted: {reason}")
        elif match := _CANCELLED_AT.search(raw):
            lines.append(f"Cancelled after page {match[1]} of {match[2]}.")
        elif raw in (mp4_md.CANCELLED_NOTE, llm_pdf_md.CUT_OFF_NOTE):
            lines.append(raw)
        elif match := _PAGES_SUCCEEDED.search(raw):
            lines.append(f"{match[1]} of {match[2]} pages converted.")
        elif match := _MISSING_IMAGES.match(raw):
            names = match[1][:_LOG_LINE_MAX]
            lines.append(f"Images the file links to were not added, so the PDF shows their description instead: {names}")
    return lines


# Most the X-Conversion-Log header may hold, as sent (JSON, non-ASCII escaped). Node's HTTP
# parser, which the Vite dev proxy runs on, rejects a response whose headers pass 16 KB, and
# the browser then gets a 502 instead of the converted file. This leaves room for the rest.
_LOG_HEADER_MAX_BYTES = 8 * 1024


def _is_summary_line(line: str) -> bool:
    return line.startswith("Cancelled after page") or bool(
        re.fullmatch(r"\d+ of \d+ pages converted\.", line)
    )


def _cap_log(lines: list[str], budget: int = _LOG_HEADER_MAX_BYTES) -> list[str]:
    """`lines`, cut down to fit in `budget` bytes of JSON.

    A long PDF where many pages fail (a rate limit, a model that keeps timing out) prints
    one line per page, enough to push the header past what the proxy accepts and lose the
    whole file. The per-page lines are kept in order until the budget runs out and the rest
    are counted in one line. The summary lines (pages converted, where a cancel stopped)
    are always kept.
    """
    if len(json.dumps(lines)) <= budget:
        return lines

    summary = [line for line in lines if _is_summary_line(line)]
    details = [line for line in lines if not _is_summary_line(line)]
    kept: list[str] = []
    for index, line in enumerate(details):
        dropped = len(details) - index
        note = f"...and {dropped} more {'line' if dropped == 1 else 'lines'} not shown."
        if len(json.dumps([*kept, line, note, *summary])) > budget:
            return [*kept, note, *summary]
        kept.append(line)
    return [*kept, *summary]


def _latest_percent(output: str) -> int | None:
    """The last percentage a converter printed (`Converting page 3/12 (25%)` or
    `Converting video (25%)`), or None."""
    matches = _PAGE_PROGRESS.findall(output)
    return int(matches[-1]) if matches else None


@app.get("/api/progress/{job_id}")
def progress(job_id: str) -> dict:
    """How far along a running conversion is, and whether it is still waiting its turn.

    The percent is None when the job isn't running (not started yet, still waiting for
    a free slot, or finished) or its converter prints no percentage, which is every
    converter except the page-by-page LLM ones (local, handwriting, OpenAI), video, and
    PDF to Markdown or text on scanned pages. `queued` is True while the job waits for a
    free slot behind other conversions.
    """
    output = _JOB_OUTPUT.get(job_id)
    return {
        "percent": None if output is None else _latest_percent(output.getvalue()),
        "queued": job_id in _JOB_QUEUED,
    }


@app.post("/api/convert/{job_id}/cancel")
def cancel_convert(job_id: str):
    """Signal a conversion to stop. A job still waiting for a slot never starts. A running
    one stops only if its converter checks the flag (the LLM, video, and PDF to Markdown
    or text converters do, between pages, frames or files); the others ignore it and run
    to completion."""
    event = _JOB_CANCEL.get(job_id)
    if event is None:
        return _error("No conversion is running for that job.", status=404)
    event.set()
    return {"ok": True}


def _stage_upload(upload: UploadFile, dest: Path, limit: int) -> int:
    """Copy an upload to `dest` in chunks so it never sits in memory whole.

    Stops once it has copied one byte more than `limit`, so a result above `limit`
    means the upload was too big. Returns the number of bytes copied.
    """
    copied = 0
    with dest.open("wb") as out:
        while chunk := upload.file.read(min(UPLOAD_CHUNK_BYTES, limit + 1 - copied)):
            out.write(chunk)
            copied += len(chunk)
            if copied > limit:
                break
    return copied


def _upload_size_problem(size: int, limit: int) -> JSONResponse | None:
    """The error response for a single upload that is over `limit` or empty, else None."""
    if size > limit:
        return _error(f"File is larger than the {_size_label(limit)} limit.")
    if not size:
        return _error("The uploaded file is empty.")
    return None


def _stage_images(images: list[UploadFile], folder: Path) -> JSONResponse | None:
    """Copy the images sent along with a Markdown file into `folder`, next to it.

    Returns the error response for the first problem (not a PNG or JPG, empty, or the images
    together over MAX_IMAGE_BYTES), else None. A file keeps its own name, since that is what
    the Markdown links to.
    """
    total = 0
    for image in images:
        name = Path(image.filename or "").name  # strips any directory components
        if Path(name).suffix.lower() not in IMAGE_EXTS:
            return _error(f"Only PNG and JPG images can be added, got '{name or 'a file with no name'}'.")
        size = _stage_upload(image, folder / name, MAX_IMAGE_BYTES - total)
        total += size
        if total > MAX_IMAGE_BYTES:
            return _error(f"The images add up to more than the {_size_label(MAX_IMAGE_BYTES)} limit.")
        if not size:
            return _error(f"'{name}' is empty.")
    return None


@contextmanager
def _open_pdf(path: Path) -> Iterator[fitz.Document]:
    """The PDF at `path`. A ValueError worded for the user when it can't be read."""
    try:
        with fitz.open(path) as doc:
            if doc.is_encrypted and not doc.authenticate(""):
                raise ValueError("This PDF is password protected.")
            yield doc
    except RuntimeError:  # PyMuPDF's errors for a broken file subclass it
        raise ValueError("This file could not be read as a PDF.") from None


def _parse_pages(pages: str, page_count: int) -> list[int]:
    """The page numbers that `3-7` or `1,4,6-8` picks, in page order, each one once.

    A ValueError worded for the user when it isn't a range or goes past `page_count`.
    """
    picked: set[int] = set()
    for part in pages.split(","):
        match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
        first = int(match[1]) if match else 0
        last = int(match[2] or first) if match else 0
        if not 1 <= first <= last:
            raise ValueError(f"'{pages}' is not a page range. Write it like 3-7 or 1,4,6-8.")
        if last > page_count:
            raise ValueError(f"There is no page {last}, this PDF only goes up to page {page_count}.")
        picked.update(range(first, last + 1))
    return sorted(picked)


def _keep_pages(staged: Path, pages: str, scratch: Path) -> list[int]:
    """Cut the staged PDF down to the picked pages, so every converter sees only those.

    Returns their numbers in the original PDF. `scratch` is a free path on the same disk,
    since PyMuPDF can't save over the file it has open. Raises ValueError like _parse_pages.
    """
    with _open_pdf(staged) as doc:
        picked = _parse_pages(pages, doc.page_count)
        doc.select([number - 1 for number in picked])
        doc.save(scratch, garbage=3)  # garbage drops what only the other pages used
    scratch.replace(staged)
    return picked


# The end of a page image's name, `_page2.png`.
_PAGE_SUFFIX = re.compile(r"_page(\d+)(?=\.\w+$)")

_PAGES_NEED_PDF = "Only a PDF can be converted by page range."


@app.post("/api/detect")
def detect(file: UploadFile = File(...)):
    """Report whether an upload's contents match the extension on its name.

    Advisory only. Nothing here blocks a conversion, and the answer never changes
    which conversions are offered, that stays driven by the extension. It takes no
    job slot either, since it runs no converter.
    """
    raw_name = Path(file.filename or "").name  # strips any directory components
    if not raw_name:
        return _error("No filename on the upload.")

    # Staged to disk because libmagic needs a real file to identify these formats.
    with job_workspace() as (_job_dir, job_in, _job_out):
        staged = job_in / raw_name
        if problem := _upload_size_problem(
            _stage_upload(file, staged, MAX_CONVERT_BYTES), MAX_CONVERT_BYTES
        ):
            return problem
        mismatch = sniff_mismatch(staged)

    return {"mismatch": mismatch}


@app.post("/api/estimate")
def estimate(
    file: UploadFile = File(...),
    target: str = Form(...),
    model: str | None = Form(None),
    pages: str | None = Form(None),
):
    """The low and high cost of a paid (OpenAI or Claude) conversion, asked before it runs.

    Takes no job slot, since it runs no converter. A JPG is one page. `pages` is the same
    range /api/convert takes, and only those pages are counted.
    """
    conv = BY_TARGET_ID.get(target)
    if conv is None or conv.provider not in CLOUD_MODELS:
        return _error(f"'{target}' is not a conversion that costs money.")
    if problem := _model_problem(conv, model):
        return problem

    raw_name = Path(file.filename or "").name  # strips any directory components
    ext = Path(raw_name).suffix.lower()
    if ext not in conv.source_exts:
        return _error(
            f"'{conv.label}' does not accept {ext or 'files with no extension'}.",
            f"It accepts: {', '.join(conv.source_exts)}",
        )

    pages = (pages or "").strip()
    if pages and ext != ".pdf":
        return _error(_PAGES_NEED_PDF)

    page_count = 1
    if ext == ".pdf":
        with job_workspace() as (_job_dir, job_in, _job_out):
            staged = job_in / "file.pdf"
            if problem := _upload_size_problem(
                _stage_upload(file, staged, MAX_CONVERT_BYTES), MAX_CONVERT_BYTES
            ):
                return problem
            try:
                with _open_pdf(staged) as doc:
                    page_count = len(_parse_pages(pages, doc.page_count)) if pages else doc.page_count
            except ValueError as problem:
                return _error(str(problem))

    low, high = cost_estimate.estimate(model, page_count, handwriting=conv.script == "Handwriting")
    return {"pages": page_count, "low": low, "high": high}


@app.post("/api/convert")
def convert(
    file: UploadFile = File(...),
    target: str = Form(...),
    model: str | None = Form(None),
    job_id: str | None = Form(None),
    images: list[UploadFile] | None = File(None),
    skip_pictures: bool = Form(False),
    pages: str | None = Form(None),
):
    """Convert one upload and send the result back, zipped when it is several files.

    `pages` limits a PDF to some of its pages, written like `3-7` or `1,4,6-8`. Empty means
    all of them.
    """
    conv = BY_TARGET_ID.get(target)
    if conv is None:
        return _error(f"Unknown conversion '{target}'.")
    if images and not conv.takes_images:
        return _error(f"'{conv.label}' does not take images.")
    if skip_pictures and not conv.takes_skip_pictures:
        return _error(f"'{conv.label}' cannot skip pictures.")

    raw_name = Path(file.filename or "").name  # strips any directory components
    if not raw_name:
        return _error("No filename on the upload.")

    stem = Path(raw_name).stem
    ext = Path(raw_name).suffix.lower()

    if ext not in conv.source_exts:
        return _error(
            f"'{conv.label}' does not accept {ext or 'files with no extension'}.",
            f"It accepts: {', '.join(conv.source_exts)}",
        )

    pages = (pages or "").strip()
    if pages and ext != ".pdf":
        return _error(_PAGES_NEED_PDF)

    missing = missing_deps(conv.requires)
    if missing:
        reason, hint = DEP_LABELS[missing[0]]
        return _error(f"Cannot run this conversion. {reason}.", hint)

    # The guardrail: a missing model, or one that isn't downloaded (local) or isn't a known
    # one (cloud), is refused here, before the upload is read, rather than failing minutes
    # into a run or billing for a model nobody chose.
    if conv.takes_model:
        problem = _model_problem(conv, model)
        if problem:
            return problem

    captured = io.StringIO()

    # The upload is staged before taking a job slot, so copying it (or rejecting it) never
    # waits behind running conversions. On success the workspace outlives this block: the
    # result is streamed from it, and the response deletes it once it is sent.
    with ExitStack() as workspace:
        job_dir, job_in, job_out = workspace.enter_context(job_workspace())
        # ext was lowercased above, so the staged extension is lowercase whatever the upload
        # was called. Leading dots come off the stem because the converters skip hidden files
        # when they look for input, and a name made only of dots becomes "file". The download
        # still takes the upload's own stem.
        staged = job_in / f"{stem.lstrip('.') or 'file'}{ext}"
        limit = _upload_limit(conv)
        if problem := _upload_size_problem(_stage_upload(file, staged, limit), limit):
            return problem
        if problem := _stage_images(images or [], job_in):
            return problem

        picked: list[int] = []
        if pages:
            try:
                picked = _keep_pages(staged, pages, job_dir / "picked.pdf")
            except ValueError as problem:
                return _error(str(problem))
            # The UI replaces a result with a new one of the same name, so the range goes in
            # the name. Cut short, since a long list of pages can pass the filename limit.
            label = "".join(pages.split())[:40]
            stem += f"_page{picked[0]}" if len(picked) == 1 else f"_pages{label}"

        if job_id:
            _JOB_QUEUED.add(job_id)
        # tracked() comes before the slot, so a job that is still queued can be cancelled
        with tracked(job_id, captured) as cancel_event, _JOB_SLOTS:
            if job_id:
                _JOB_QUEUED.discard(job_id)
            if cancel_event.is_set():
                return _error("Conversion cancelled.", status=409)
            try:
                with capture_output(captured):
                    extra = (model,) if conv.takes_model else ()
                    if conv.takes_model or conv.takes_cancel:
                        extra += (cancel_event.is_set,)
                    if conv.takes_skip_pictures:
                        extra += (skip_pictures,)
                    result = conv.invoke(job_in, job_out, staged, *extra)
            except Exception as exc:
                traceback.print_exc()
                return _error(
                    f"{conv.label} conversion failed.",
                    f"{exc!r}\n{_tail(captured.getvalue())}",
                    status=500,
                )

            produced = sorted(p for p in job_out.rglob("*") if p.is_file())
            if not produced:
                # Batch converters return a diagnostic string; single-file ones return
                # False and print the real reason, which is why stdout is captured.
                detail = result if isinstance(result, str) else _tail(captured.getvalue())
                return _error(f"{conv.label} conversion produced no output.", detail or None)

            if len(produced) == 1:
                result_file = produced[0]
                filename = f"{stem}{conv.target_ext}"
                media_type = "application/octet-stream"
            else:
                # Written next to output/, not in it, and to disk rather than memory
                result_file = job_dir / "result.zip"
                with zipfile.ZipFile(result_file, "w", zipfile.ZIP_DEFLATED) as archive:
                    for path in produced:
                        name = str(path.relative_to(job_out))
                        if picked:  # the converter counted from 1, put the PDF's own numbers back
                            name = _PAGE_SUFFIX.sub(lambda m: f"_page{picked[int(m[1]) - 1]}", name)
                        archive.write(path, name)
                filename = f"{stem}.zip"
                media_type = "application/zip"

        cleanup = workspace.pop_all().close

    # JSON keeps the header plain ASCII whatever the error text contains.
    headers = {
        "Content-Disposition": _content_disposition(filename),
        "X-Conversion-Log": json.dumps(_cap_log(_plain_log(captured.getvalue()))),
    }

    return _StreamedFile(result_file, cleanup, media_type=media_type, headers=headers)


@app.post("/api/combine")
def combine(files: list[UploadFile] = File(...)):
    """Combine two or more uploads of one format into a single file.

    Files are merged in the order they arrive, which is the order the user added
    them. Nothing is re-sorted here or in combine_files() for an explicit file list.
    """
    if len(files) < 2:
        return _error("Pick at least two files to combine.")

    names = [Path(item.filename or "").name for item in files]
    if not all(names):
        return _error("One of the uploads has no filename.")

    extensions = sorted({combine_files.canonical_suffix(Path(n)) for n in names})
    if len(extensions) > 1:
        return _error(
            "All files must have the same extension.",
            f"Got: {', '.join(extensions)}",
        )

    target_ext = extensions[0]
    if not target_ext:
        return _error("Files need an extension so the combined type is known.")

    captured = io.StringIO()

    # Uploads are staged before taking a job slot, and the result streamed from the
    # workspace, same as in convert().
    with ExitStack() as workspace:
        job_dir, job_in, job_out = workspace.enter_context(job_workspace())
        staged_names: list[str] = []
        total = 0

        for item, raw_name in zip(files, names):
            # Two uploads can share a name, and the second would overwrite the first.
            # Suffixing keeps both, and keeps the count honest.
            stem, suffix = Path(raw_name).stem, Path(raw_name).suffix
            name, counter = raw_name, 2
            while name in staged_names:
                name = f"{stem}_{counter}{suffix}"
                counter += 1

            size = _stage_upload(item, job_in / name, MAX_COMBINE_BYTES - total)
            total += size
            if total > MAX_COMBINE_BYTES:
                return _error(
                    f"Files add up to more than the "
                    f"{MAX_COMBINE_BYTES // (1024 * 1024)} MB limit."
                )
            if not size:
                return _error(f"'{raw_name}' is empty.")

            staged_names.append(name)

        with _JOB_SLOTS:
            try:
                with capture_output(captured):
                    ok = combine_files.combine_files(
                        staged_names, input_dir=job_in, output_dir=job_out)
            except Exception as exc:
                traceback.print_exc()
                return _error("Combining failed.", f"{exc!r}\n{_tail(captured.getvalue())}",
                              status=500)

            produced = sorted(p for p in job_out.rglob("*") if p.is_file())
            if not ok or not produced:
                # combine_files() reports the reason on stdout and returns False.
                return _error("Combining failed.", _tail(captured.getvalue()) or None)

            result_file = produced[0]

        cleanup = workspace.pop_all().close

    return _StreamedFile(
        result_file, cleanup,
        media_type="application/octet-stream",
        headers={"Content-Disposition": _content_disposition(result_file.name)},
    )


def _tail(text: str, lines: int = 15) -> str:
    """Last few lines of captured converter output, for error messages."""
    kept = [line for line in text.strip().splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


# The built UI (`pnpm build`), served at / so one port carries both the UI and the API, as
# in the Docker image. Mounted last so the /api routes above still match first. In
# development Vite serves the UI and proxies /api here instead.
FRONTEND_DIST = BACKEND.parent / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
