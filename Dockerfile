# The whole app in one image: the backend serves the built UI and the API on port 8023.
# Build with `docker compose build`, see docker-compose.yml.

# Builds the React UI, which the backend serves from frontend/dist
FROM node:22-slim AS frontend
WORKDIR /frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

FROM python:3.12-slim

# Every system tool a converter calls. libgl1 and libglib2.0-0 are what opencv-python needs
# at import, fontconfig and DejaVu give md_pdf a mono font.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libmagic1 \
        tesseract-ocr \
        pandoc \
        texlive-xetex texlive-latex-recommended texlive-latex-extra texlive-fonts-recommended \
        texlive-plain-generic lmodern \
        libreoffice-writer libreoffice-calc libreoffice-impress \
        chromium \
        fontconfig fonts-dejavu-core \
        r-base-core r-cran-rmarkdown \
        libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app

# Dependencies first, so a code change doesn't reinstall them
COPY pyproject.toml uv.lock ./
RUN UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --no-install-project

COPY backend/ backend/
COPY --from=frontend /frontend/dist frontend/dist

# The venv's tools (uvicorn, jupyter for ipynb_pdf) on the PATH
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8023
# 0.0.0.0 so the published port can reach it. docker-compose.yml publishes it on the host's
# 127.0.0.1 only, since there is no login.
CMD ["uvicorn", "server:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8023", \
     "--loop", "asyncio"]
