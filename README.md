# File Converter

![Converting a PDF to Markdown in the web UI](docs/convert.gif)

![Converting a PDF to Markdown with a local model](docs/llm.gif)

## Run it

Built and tested on macOS only. Chrome, LibreOffice and a monospace font are looked for on Linux
and Windows too, but nothing there is tested, so expect some converters to fail. The `brew`
commands below are for macOS.

Needs [uv](https://docs.astral.sh/uv/), Node 22 and pnpm (`corepack enable` picks the version in
`frontend/package.json`). Install the [system tools](#system-tools) first. `uv sync` and `pnpm install` only cover the
Python and frontend packages, and the backend won't start without libmagic.

```bash
# Terminal 1: frontend
cd frontend && pnpm install && pnpm dev

# Terminal 2: backend (the flags are required)
uv sync
uv run uvicorn server:app --app-dir backend --reload --port 8019 --loop asyncio
```

Open the address Vite prints. Both have to be running.

### With Docker

The image has every system tool in it, so this works on any OS with nothing else installed
but Docker:

```bash
docker compose up --build
```

Open http://localhost:8023. The first build takes several minutes and the image is about 4.5 GB.

- It only answers on this computer, like the local setup.
- Local models use the Ollama running on your computer (outside Docker), so they keep its GPU.
- Whisper models are kept in a Docker volume, so they download once.
- API keys aren't passed in yet, so the OpenAI and Anthropic routes don't work in Docker.
- Mermaid diagrams don't render, since mermaid-filter isn't in the image.

Pick files, pick a target format, convert, download. **View** previews a file before or
after converting, and shows a CSV as a table (its first 1,000 rows). The
**Convert Files (LLM)** tab turns PDFs and handwriting photos into Markdown with an LLM: local Ollama (free, pull the model first with `ollama pull <model>`),
OpenAI, or Anthropic (the last two cost money and need `OPENAI_API_KEY` or
`ANTHROPIC_API_KEY` in a `.env` file at the repo root, copy `.env.example` to start).
Before an OpenAI or Anthropic conversion runs, it shows a rough cost range and asks you to
confirm. Their results are saved in the browser for 24 hours, so they come back after a reload or
a closed tab, then get deleted.
For a typed PDF on a local model (not `glm-ocr`), **Skip textless images** asks the model
to leave out photos and drawings that have no writing. It may not always do it.

## What it converts

- **PDF** to Markdown (OCR or LLM), text (OCR), Word, PNG, JPG
- **Word** to Markdown, PDF, text
- **PowerPoint** to PDF, Markdown
- **Markdown, HTML, TXT, SQL, Jupyter, R Markdown** to PDF
- **Markdown** to HTML, Word
- **HTML** to Markdown, SVG
- **R** to R Markdown
- **Excel** to CSV, Markdown, PDF
- **CSV** to Excel, Markdown, JSON
- **JSON** to CSV
- **JSON and TOON** to each other, TOON to Markdown or PDF, and the tables in Markdown or PDF to TOON
- **JPG, PNG, GIF, WebP, HEIC** to PDF, PNG, JPG, WebP, SVG, Markdown or text (which ones depends on the source)
- **BMP, TIFF** to Markdown or text
- **SVG** to PDF, PNG
- **MP4, MP3, WAV, M4A** to Markdown: speech (Whisper, downloaded on first use), plus on-screen
  text (OCR) for MP4, under the Video / Audio option on the LLM tab
- Combine several files of one type into one

Every script is in `backend/<from>_<to>.py`. Each runs on its own: create `backend/input/` (it is
gitignored, so a fresh clone doesn't have it), drop files in, run the script (for example `uv run python backend/csv_md.py`), and find the
results in `backend/output/`.

## System tools

Only the conversion you use needs its tool:

```bash
brew install libmagic                   # web UI server, always needed
brew install tesseract                  # OCR
brew install pandoc                     # Word, Markdown and HTML conversions
brew install --cask mactex              # Markdown and Jupyter to PDF
brew install --cask libreoffice         # Word and Excel to PDF, PowerPoint
brew install r                          # R Markdown, plus the rmarkdown R package
brew install ollama                     # local LLM
```

HTML to PDF or SVG and SVG to PDF or PNG need Google Chrome. Mermaid diagrams in Markdown to PDF
need `pnpm add -g mermaid-filter`.

## Test

The same checks CI runs:

```bash
uv run ruff check backend
uv run pytest
cd frontend && pnpm lint && pnpm test && pnpm build
```

Tests that need a missing tool are skipped, not failed. CI installs `libmagic`, `tesseract`,
`pandoc`, LibreOffice and BasicTeX first. It runs the backend checks only when something they
use changes, and the frontend checks only when the frontend changes.

## Good to know

- There is no login and the converters run on whatever you upload, so keep the backend on localhost
  (don't start it with `--host 0.0.0.0`) and don't convert files you don't trust.
- The backend refuses requests from other websites and from host names other than localhost,
  so open the UI at `http://localhost:3004` (or `127.0.0.1`), not a LAN address.
- Converting a file again overwrites the old output, and the script prints a message when it does.
- Combine only works on files that share one extension, and keeps the order you added them.
- Markdown to Word, and Markdown to PDF on macOS, can't use pictures from elsewhere on your
  computer. Keep them in the Markdown file's folder, or add them in the web UI's Images box.
- **Pages to convert** in the web UI limits a PDF to some of its pages, like `3-7` or `1,4,6-8`.
  Leave it empty for all of them. Several PDFs share the one range.
- **Use LiteParse** (PDF to Markdown) reads the PDF's text with another library. Headings, code
  blocks and paragraphs come out better, but it can scramble a table that has no borders.
- **Text (tables/layout)** (images to text) is slower, but better for grids and columns.
- Excel to PDF puts each sheet on one page, as large as the sheet needs.
- A file to convert is capped at 500 MB, a PowerPoint at 1.5 GB, and a video or audio file at 5 GB. Combine takes up to 500 MB across all its files.
- The web UI runs up to 4 conversions at once. A fifth (another tab, say) waits for a free
  slot, and the progress bar says "Waiting for another conversion...".
- Long PDFs on the LLM tab: the Claude path caps at about 100 pages (32 MB). A reply cut
  off at the output limit is saved as far as it got, and the result log says so. The OpenAI
  path goes page by page: one that fails (a rate limit, say) is skipped and listed in the
  result log, and the rest are kept. Use Claude for long ones.
- The LLM scripts convert every file in `backend/input/`, one at a time. If the files add up to
  more than 100 MB, they wait 30 seconds between files to go easy on memory.
- Markdown and PDF to TOON convert tables only, and a file with none fails. A PDF table needs ruling
  lines and two or more columns. TOON to PDF draws Latin text only, so Chinese or emoji fails instead
  of printing boxes.
- PDF to Word keeps the layout but does no OCR, so scanned pages don't become text. Use PDF to
  Markdown or text for those.
- OCR is English-only on purpose. Other languages come back as garbled English, not an error.
- Handwriting reads better from a scan than from a phone photo.

Some chains give bad output, see [CONVERSIONS.md](CONVERSIONS.md).
