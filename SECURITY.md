# Security

## How it's meant to run

file-converter is a local tool. Run the backend on `127.0.0.1` only and don't expose it to a network:

- There is no login. Anyone who can reach the backend can convert files with it, including the paid LLM routes on your API keys.
- The backend refuses requests that don't come from the local UI (`RejectNonLocalRequests` in `backend/server.py`), so a website open in your browser can't send it files.
- Converting an `.Rmd` file runs the R code inside it. Only convert R Markdown you trust.
- Uploads are handed to external tools (pandoc, LaTeX, LibreOffice, Chrome, Tesseract). Each one is stopped after 300 seconds, and pandoc runs sandboxed, but none of them run in a container.

## Reporting a vulnerability

Report it privately through [GitHub's security advisories](https://github.com/evanpersinger/file-converter/security/advisories/new) instead of opening a public issue.
