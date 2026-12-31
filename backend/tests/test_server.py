"""Tests for server.py, the FastAPI backend behind the web UI.

Every conversion the app performs routes through this file, and it is where the
user-controlled parts of a request meet the filesystem. Three groups here: invariants
the REGISTRY has to hold for the UI to be built correctly, the request paths that
should be rejected, and the ones that should work end to end.
"""

import contextvars
import io
import json
import re
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fitz
import pandas as pd
import pytest
import requests
from fastapi.testclient import TestClient
from PIL import Image

import server


@pytest.fixture
def jobs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the per-request scratch directory at a tmp_path.

    server.py deliberately keeps it inside the repo rather than the system temp dir,
    so without this every test would leave directories in the real .webui_jobs/.
    """
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setattr(server, "JOBS_ROOT", root)
    return root


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(server.app) as test_client:
        yield test_client


@pytest.fixture
def ollama_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the converters' /api/version reachability check pass, so a test that mocks the
    page conversion doesn't also need an Ollama server running."""
    monkeypatch.setattr(
        server.llm_pdf_md.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(raise_for_status=lambda: None),
    )


# Registry invariants


def test_target_ids_are_unique() -> None:
    """BY_TARGET_ID is a dict built from these, so a duplicate would silently shadow a
    conversion and make it unreachable from the UI."""
    ids = [c.target_id for c in server.REGISTRY]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("conv", server.REGISTRY, ids=lambda c: c.target_id)
def test_source_extensions_are_lowercase_and_dotted(conv: server.Conversion) -> None:
    """The convert handler lowercases the uploaded extension before comparing against
    these, so an uppercase entry could never match anything.

    target_ext is deliberately not held to this: it only names the output file, and
    R Markdown is conventionally .Rmd. Everything that consumes it lowercases first,
    including the frontend's extensionOf.
    """
    for ext in conv.source_exts:
        assert ext.startswith(".")
        assert ext == ext.lower()
    assert conv.target_ext.startswith(".")


def test_a_produced_rmd_is_accepted_back_as_a_source() -> None:
    """r->rmd names its output .Rmd, the conventional R Markdown spelling, while
    rmd->pdf accepts .rmd. The two only line up because the convert handler lowercases
    the uploaded extension first, so this pins the one place that mismatch matters."""
    produced = server.BY_TARGET_ID["r->rmd"].target_ext
    assert produced.lower() in server.BY_TARGET_ID["rmd->pdf"].source_exts


@pytest.mark.parametrize("conv", server.REGISTRY, ids=lambda c: c.target_id)
def test_every_requirement_has_a_label(conv: server.Conversion) -> None:
    """/api/formats does DEP_LABELS[missing[0]] with no fallback, so a requires entry
    with no label raises a KeyError on a page load rather than at import."""
    for requirement in conv.requires:
        assert requirement in server.DEP_LABELS


def test_every_llm_route_has_its_own_script_and_provider() -> None:
    """The LLM tab finds the route for a pair of picks (a Markdown format and a model's
    provider) by matching these two, so each needs both and no two routes can share a pair."""
    pairs = [(c.script, c.provider) for c in server.REGISTRY if c.group == "llm"]

    assert all(script and provider for script, provider in pairs)
    assert len(pairs) == len(set(pairs))


# Endpoints


def test_formats_returns_the_three_maps(client: TestClient) -> None:
    body = client.get("/api/formats").json()

    assert set(body) == {"allFormats", "byExtension", "unavailable"}
    assert {"ext": ".xlsx", "name": "XLSX"} in body["allFormats"]
    # csv converts to something with no external dependency, so it is always offered.
    assert ".csv" in body["byExtension"]


def test_every_offered_conversion_names_a_real_target(client: TestClient) -> None:
    body = client.get("/api/formats").json()
    offered = {e["id"] for entries in body["byExtension"].values() for e in entries}
    blocked = {e["id"] for entries in body["unavailable"].values() for e in entries}

    assert offered <= set(server.BY_TARGET_ID)
    assert blocked <= set(server.BY_TARGET_ID)


# Rejected requests


@pytest.mark.parametrize("origin", [
    "https://evil.example",
    "http://localhost.evil.example",
    "null",  # a sandboxed iframe or a file:// page
])
def test_a_conversion_posted_from_another_site_is_rejected(
    client: TestClient, jobs_root: Path, origin: str
) -> None:
    """Any open website could otherwise make the browser POST a file here and run it."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->md"},
        files={"file": ("a.csv", b"a\n1\n")},
        headers={"Origin": origin},
    )
    assert response.status_code == 403
    assert list(jobs_root.iterdir()) == []


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8019", "192.168.1.5:8019"])
def test_a_request_under_a_non_local_host_name_is_rejected(
    client: TestClient, host: str
) -> None:
    """A DNS rebinding page reaches the server under its own domain name."""
    response = client.get("/api/formats", headers={"Host": host})
    assert response.status_code == 403


@pytest.mark.parametrize("origin", [
    "http://localhost:3004",
    "http://127.0.0.1:3004",
    "http://[::1]:3004",
])
def test_the_ui_on_a_local_origin_is_allowed(client: TestClient, origin: str) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->md"},
        files={"file": ("a.csv", b"a\n1\n")},
        headers={"Origin": origin, "Host": "localhost:8019"},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("host", ["localhost:8019", "127.0.0.1:8019", "[::1]:8019", "LOCALHOST"])
def test_a_request_with_no_origin_on_a_local_host_is_allowed(
    client: TestClient, host: str
) -> None:
    """curl and scripts send no Origin."""
    assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_an_unknown_target_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->nonsense"},
        files={"file": ("a.csv", b"a\n1\n")},
    )
    assert response.status_code == 400
    assert "Unknown conversion" in response.json()["error"]


def test_a_source_extension_the_conversion_does_not_accept_is_rejected(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 400
    body = response.json()
    assert ".pdf" in body["error"]
    assert ".csv" in body["hint"]


def test_json_to_excel_keeps_every_value_as_written(client: TestClient, jobs_root: Path) -> None:
    rows = [
        {"code": "007", "name": "Smith, J", "note": "=1+1", "count": 3, "tags": ["a", "b"]},
        {"code": "012", "name": "Ünal", "note": "line one\nline two", "count": 4, "tags": None},
    ]

    response = client.post(
        "/api/convert",
        data={"target": "json->xlsx"},
        files={"file": ("people.json", json.dumps(rows).encode())},
    )

    assert response.status_code == 200
    assert "people.xlsx" in response.headers["content-disposition"]
    sheet = pd.read_excel(io.BytesIO(response.content), dtype=object, keep_default_na=False)
    assert sheet.to_dict("records") == [
        {"code": "007", "name": "Smith, J", "note": "=1+1", "count": 3, "tags": '["a", "b"]'},
        {"code": "012", "name": "Ünal", "note": "line one\nline two", "count": 4, "tags": ""},
    ]
    assert not list(jobs_root.iterdir())


def test_json_to_excel_reports_the_json_problem_not_a_missing_csv(
    client: TestClient, jobs_root: Path,
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "json->xlsx"},
        files={"file": ("bad.json", b'{"not": "a list"}')},
    )

    assert response.status_code == 400
    assert "expected a list of objects" in response.json()["hint"]


@pytest.fixture
def rmarkdown_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """R to PDF with rmarkdown replaced: records the .Rmd it was handed and writes a stub PDF
    where render() would. Set "error" to make the render fail with that R message."""
    monkeypatch.setitem(server.DEPS, "pandoc", lambda: True)
    monkeypatch.setitem(server.DEPS, "latex", lambda: True)
    monkeypatch.setattr(server.Rmd_pdf, "which", lambda tool: f"/usr/bin/{tool}")
    seen: dict[str, Any] = {"error": None}

    def fake_run_tool(cmd: list[str]) -> subprocess.CompletedProcess:
        # render("<rmd>", output_format="pdf_document", output_file="<pdf>", output_dir="<dir>")
        rendered, _, pdf_name, out_dir = re.findall(r'"([^"]*)"', cmd[2])
        seen["rmd"] = Path(rendered).read_text(encoding="utf-8")
        if seen["error"]:
            return subprocess.CompletedProcess(cmd, 1, "", seen["error"])
        (Path(out_dir) / pdf_name).write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(server.Rmd_pdf, "run_tool", fake_run_tool)
    return seen


def test_r_to_pdf_hands_rmarkdown_the_script_unchanged(
    client: TestClient, jobs_root: Path, rmarkdown_stub: dict[str, Any],
) -> None:
    script = 'library(dplyr)\n# Résumé\nx <- c(1, 2) %>% sum()\nprint(paste("total:", x))\n'

    response = client.post(
        "/api/convert",
        data={"target": "r->pdf"},
        files={"file": ("analysis.R", script.encode())},
    )

    assert response.status_code == 200
    assert "analysis.pdf" in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")
    assert f"```{{r}}\n{script}```\n" in rmarkdown_stub["rmd"]
    assert not list(jobs_root.iterdir())


def test_r_to_pdf_shows_the_r_error_when_the_script_fails(
    client: TestClient, jobs_root: Path, rmarkdown_stub: dict[str, Any],
) -> None:
    rmarkdown_stub["error"] = "Error in library(nope): there is no package called 'nope'"

    response = client.post(
        "/api/convert",
        data={"target": "r->pdf"},
        files={"file": ("analysis.R", b"library(nope)\n")},
    )

    assert response.status_code == 400
    assert "there is no package called 'nope'" in response.json()["hint"]


@pytest.fixture
def md_pdf_without_pandoc(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Markdown to PDF with pandoc replaced: the converter records the files staged in its
    input folder and writes a stub PDF, and the pandoc and LaTeX checks pass."""
    monkeypatch.setitem(server.DEPS, "pandoc", lambda: True)
    monkeypatch.setitem(server.DEPS, "latex", lambda: True)
    seen: dict[str, list[str]] = {}

    def fake_convert(md_path: str, output_path: str | None, input_dir: Path, output_dir: Path) -> bool:
        seen["staged"] = sorted(p.name for p in Path(input_dir).iterdir())
        (Path(output_dir) / "doc.pdf").write_bytes(b"%PDF-1.4\n")
        return True

    monkeypatch.setattr(server.md_pdf, "convert_md_to_pdf", fake_convert)
    return seen


def test_images_sent_with_a_markdown_file_are_staged_next_to_it(
    client: TestClient, jobs_root: Path, md_pdf_without_pandoc: dict[str, list[str]]
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "md->pdf"},
        files=[
            ("file", ("doc.md", b"# hi")),
            ("images", ("a.png", b"x")),
            ("images", ("photo.jpg", b"y")),
            ("images", ("scan.JPEG", b"z")),
        ],
    )

    assert response.status_code == 200
    assert md_pdf_without_pandoc["staged"] == ["a.png", "doc.md", "photo.jpg", "scan.JPEG"]


@pytest.mark.parametrize("image, problem", [
    (("a.gif", b"x"), "Only PNG and JPG images"),
    (("a.png", b""), "is empty"),
    (("a.png", b"0123456789"), "add up to more than"),
])
def test_an_image_that_cannot_be_staged_is_rejected(
    client: TestClient,
    jobs_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    md_pdf_without_pandoc: dict[str, list[str]],
    image: tuple[str, bytes],
    problem: str,
) -> None:
    monkeypatch.setattr(server, "MAX_IMAGE_BYTES", 5)

    response = client.post(
        "/api/convert",
        data={"target": "md->pdf"},
        files=[("file", ("doc.md", b"# hi")), ("images", image)],
    )

    assert response.status_code == 400
    assert problem in response.json()["error"]
    assert md_pdf_without_pandoc == {}


def test_formats_say_which_conversions_take_images(client: TestClient) -> None:
    body = client.get("/api/formats").json()
    entries = {
        entry["id"]: entry
        for formats in (body["byExtension"], body["unavailable"])
        for targets in formats.values()
        for entry in targets
    }

    assert entries["md->pdf"]["takesImages"] is True
    assert "takesImages" not in entries["md->toon"]


@pytest.mark.parametrize("ext", ["txt", "sql"])
def test_undrawable_characters_reach_the_pdf_result_log(
    client: TestClient, jobs_root: Path, ext: str
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": f"{ext}->pdf"},
        files={"file": (f"notes.{ext}", "café 你好你".encode())},
    )

    assert response.status_code == 200
    assert json.loads(response.headers["X-Conversion-Log"]) == [
        "Warning: 2 character(s) can't be drawn and will be blank or wrong in the PDF: 你好"
    ]


@pytest.mark.parametrize("ext", ["txt", "sql"])
@pytest.mark.parametrize("text", ["hello", "你好"])
def test_utf16_pdf_upload_explains_the_encoding_error(
    client: TestClient, jobs_root: Path, ext: str, text: str
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": f"{ext}->pdf"},
        files={"file": (f"notes.{ext}", text.encode("utf-16"))},
    )

    assert response.status_code == 400
    assert "UTF-16 is not supported" in response.json()["hint"]


def test_images_the_markdown_links_but_nobody_added_are_listed_in_the_result_log(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real md_pdf warning goes through to the log, only pandoc is replaced."""
    monkeypatch.setitem(server.DEPS, "pandoc", lambda: True)
    monkeypatch.setitem(server.DEPS, "latex", lambda: True)
    monkeypatch.setattr(server.md_pdf, "which", lambda name: f"/usr/bin/{name}")

    def fake_run_pandoc(rich_md, safe_md, output_path, input_name, resource_dir=None) -> bool:
        output_path.write_bytes(b"%PDF-1.4\n")
        return True

    monkeypatch.setattr(server.md_pdf, "run_pandoc", fake_run_pandoc)

    response = client.post(
        "/api/convert",
        data={"target": "md->pdf"},
        files={"file": ("doc.md", b"![A](a.png)\n\n![B](b.jpg)\n")},
    )

    assert response.status_code == 200
    assert json.loads(response.headers["X-Conversion-Log"]) == [
        "Images the file links to were not added, so the PDF shows their description instead: a.png, b.jpg"
    ]


def test_images_sent_to_a_conversion_that_takes_none_are_rejected(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->md"},
        files=[("file", ("a.csv", b"a\n1\n")), ("images", ("a.png", b"x"))],
    )

    assert response.status_code == 400
    assert "does not take images" in response.json()["error"]


def test_a_local_conversion_without_a_model_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:4b"])

    response = client.post(
        "/api/convert",
        data={"target": "pdf->md-local"},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 400
    assert "Pick a model" in response.json()["error"]


def test_a_local_model_that_is_not_downloaded_is_rejected_with_the_pull_command(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:4b"])

    response = client.post(
        "/api/convert",
        data={"target": "pdf->md-local", "model": "qwen3.5:9b"},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 400
    body = response.json()
    assert "not downloaded" in body["error"]
    assert "ollama pull qwen3.5:9b" in body["hint"]


_CLOUD_ROUTES = [
    ("pdf->md-ai", "OPENAI_API_KEY", "convert_pdf_to_markdown_openai", "gpt-4o"),
    ("pdf->md-claude", "ANTHROPIC_API_KEY", "convert_pdf_to_markdown_anthropic", "claude-sonnet-5"),
]


@pytest.mark.parametrize(("target_id", "key_var", "_func", "_model"), _CLOUD_ROUTES)
def test_a_cloud_conversion_without_a_model_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
    target_id: str, key_var: str, _func: str, _model: str,
) -> None:
    """No default model: the request is refused before anything runs or bills."""
    monkeypatch.setenv(key_var, "test-key")

    response = client.post(
        "/api/convert",
        data={"target": target_id},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 400
    assert "Pick a model" in response.json()["error"]


@pytest.mark.parametrize(("target_id", "key_var", "_func", "_model"), _CLOUD_ROUTES)
def test_a_cloud_model_that_is_not_a_known_one_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
    target_id: str, key_var: str, _func: str, _model: str,
) -> None:
    monkeypatch.setenv(key_var, "test-key")

    response = client.post(
        "/api/convert",
        data={"target": target_id, "model": "not-a-real-model"},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 400
    body = response.json()
    assert "not a model" in body["error"]
    assert _model in body["hint"]


@pytest.mark.parametrize(("target_id", "key_var", "func", "model"), _CLOUD_ROUTES)
def test_a_cloud_conversion_uses_the_model_the_user_chose(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch,
    target_id: str, key_var: str, func: str, model: str,
) -> None:
    """The model in the request form has to be the one that reaches the provider."""
    monkeypatch.setenv(key_var, "test-key")
    calls: list[str] = []
    monkeypatch.setattr(
        server.llm_pdf_md, func, lambda chosen, *_: calls.append(chosen) or "done"
    )

    client.post(
        "/api/convert",
        data={"target": target_id, "model": model},
        files={"file": ("a.pdf", b"%PDF-1.4\n")},
    )

    assert calls == [model]


_CLOUD_HANDWRITING_ROUTES = [
    ("handwriting->md-ai", "OPENAI_API_KEY", "convert_handwriting_to_markdown_openai", "gpt-4o"),
    ("handwriting->md-claude", "ANTHROPIC_API_KEY", "convert_handwriting_to_markdown_anthropic", "claude-sonnet-5"),
]


@pytest.mark.parametrize(("target_id", "key_var", "func", "model"), _CLOUD_HANDWRITING_ROUTES)
def test_a_cloud_handwriting_conversion_uses_the_model_the_user_chose(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch,
    target_id: str, key_var: str, func: str, model: str,
) -> None:
    monkeypatch.setenv(key_var, "test-key")
    calls: list[str] = []
    monkeypatch.setattr(
        server.llm_md, func, lambda chosen, *_: calls.append(chosen) or "done"
    )

    client.post(
        "/api/convert",
        data={"target": target_id, "model": model},
        files={"file": ("a.jpg", b"not really a jpg")},
    )

    assert calls == [model]


@pytest.mark.usefixtures("ollama_reachable")
def test_a_local_conversion_uses_the_model_the_user_chose(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model in the request form has to be the one that actually reaches Ollama,
    not just the one that passed the installed check."""
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b"])
    calls: list[str] = []
    monkeypatch.setattr(
        server.llm_pdf_md,
        "_convert_page_ollama",
        lambda image_b64, model, prompt: calls.append(model) or "text",
    )

    pdf_path = tmp_path / "doc.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "pdf->md-local", "model": "qwen3.5:9b"},
        files={"file": ("doc.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert calls == ["qwen3.5:9b"]


@pytest.mark.usefixtures("ollama_reachable")
def test_a_local_conversion_returns_partial_output_when_cancelled(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling mid-conversion should still hand back whatever pages finished before
    the flag was set, not fail the request or lose that work."""
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b"])
    job_id = "cancel-mid-job"
    calls: list[str] = []

    def fake_convert_page(image_b64: str, model: str, prompt: str) -> str:
        calls.append(model)
        server._JOB_CANCEL[job_id].set()  # same event /api/convert/{job_id}/cancel sets
        return f"page {len(calls)}"

    monkeypatch.setattr(server.llm_pdf_md, "_convert_page_ollama", fake_convert_page)

    pdf_path = tmp_path / "doc.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_text((72, 72), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "pdf->md-local", "model": "qwen3.5:9b", "job_id": job_id},
        files={"file": ("doc.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert response.content == b"page 1"
    assert len(calls) == 1


@pytest.mark.usefixtures("ollama_reachable")
def test_a_local_conversion_reports_what_happened_to_each_page_in_plain_sentences(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b"])
    calls: list[str] = []

    def fake_convert_page(image_b64: str, model: str, prompt: str) -> str:
        calls.append(model)
        if len(calls) == 2:
            raise requests.exceptions.ReadTimeout("timed out")
        return f"page {len(calls)}"

    monkeypatch.setattr(server.llm_pdf_md, "_convert_page_ollama", fake_convert_page)

    pdf_path = tmp_path / "doc.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_text((72, 72), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "pdf->md-local", "model": "qwen3.5:9b"},
        files={"file": ("doc.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert json.loads(response.headers["X-Conversion-Log"]) == [
        "Page 2 of 3 could not be converted: timed out",
        "2 of 3 pages converted.",
    ]


@pytest.mark.usefixtures("ollama_reachable")
def test_a_model_note_from_the_handwriting_route_shows_up_in_the_log_not_the_file(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b"])
    monkeypatch.setattr(
        server.llm_md,
        "_convert_page_ollama",
        lambda image_b64, model, prompt: "page text\n---NOTES---\nSome words were unclear",
    )

    pdf_path = tmp_path / "doc.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "handwriting->md", "model": "qwen3.5:9b"},
        files={"file": ("doc.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert response.content == b"page text"
    assert json.loads(response.headers["X-Conversion-Log"]) == [
        "Model note on page 1: Some words were unclear",
        "1 of 1 pages converted.",
    ]



def test_a_long_log_is_cut_down_to_fit_in_the_response_header(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ollama_reachable: None,
) -> None:
    """A long PDF where most pages fail prints a line per page. Sent whole, that pushes the
    header past the 16 KB the Vite proxy's HTTP parser takes, and the user gets a 502 instead
    of the pages that did convert."""
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["qwen3.5:9b"])

    def convert_page(image_b64, model, prompt):
        convert_page.calls += 1
        if convert_page.calls % 10:
            raise RuntimeError("The model timed out reading this page. " + "x" * 150)
        return "page text"

    convert_page.calls = 0
    monkeypatch.setattr(server.llm_md, "_convert_page_ollama", convert_page)

    pdf_path = tmp_path / "long.pdf"
    doc = fitz.open()
    for _ in range(150):
        doc.new_page(width=100, height=100).insert_text((10, 50), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "handwriting->md", "model": "qwen3.5:9b"},
        files={"file": ("long.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    header = response.headers["X-Conversion-Log"]
    assert len(header) <= server._LOG_HEADER_MAX_BYTES
    log = json.loads(header)
    assert log[0].startswith("Page 1 of 150 could not be converted")
    assert re.fullmatch(r"\.\.\.and \d+ more lines not shown\.", log[-2])
    assert log[-1] == "15 of 150 pages converted."


def test_a_capped_log_keeps_the_cancel_line() -> None:
    output = "".join(
        f"Skipping page {i}/90, failed to convert: {'x' * 100}\n" for i in range(1, 80)
    )
    output += "Cancelled after page 80/90\n"
    output += "Converted a.pdf to a.md (1/80 pages succeeded)\n"
    capped = server._cap_log(server._plain_log(output), budget=1000)
    assert len(json.dumps(capped)) <= 1000
    assert capped[-2:] == ["Cancelled after page 80 of 90.", "1 of 80 pages converted."]
    assert capped[-3].startswith("...and ")


def test_a_cancelled_video_says_so_in_the_log() -> None:
    output = f"\rConverting video (62%)\r{server.mp4_md.CANCELLED_NOTE}\n"
    assert server._plain_log(output) == [server.mp4_md.CANCELLED_NOTE]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("pdf->md", "<!-- page 1 -->\n\nfirst page\n"),
        ("pdf->md-liteparse", "<!-- page 1 -->\n\nfirst page\n"),
        ("pdf->txt", "first page\n"),
    ],
)
def test_cancelling_a_scanned_pdf_returns_the_pages_already_read(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    target: str, expected: str,
) -> None:
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)

    def read_page(page: fitz.Page) -> str:
        server._JOB_CANCEL["pdf-job"].set()  # Cancel arrives while page 1 is being read
        return "first page"

    monkeypatch.setattr(server.pdf_md, "ocr_page", read_page)
    pdf_path = tmp_path / "scan.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": target, "job_id": "pdf-job"},
        files={"file": ("scan.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert response.text == expected
    assert json.loads(response.headers["X-Conversion-Log"]) == [
        "Cancelled after page 1 of 3.",
        "1 of 3 pages converted.",
    ]


@pytest.mark.parametrize(
    ("target", "expected"),
    [("pdf->md", "long enough to\nwrap here."), ("pdf->md-liteparse", "long enough to wrap here.")],
)
def test_only_the_liteparse_route_reads_a_pdf_with_liteparse(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch, target: str, expected: str
) -> None:
    """LiteParse joins a wrapped paragraph, the default converter keeps its line break."""
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "This paragraph is long enough to\nwrap here.")

    response = client.post(
        "/api/convert", data={"target": target}, files={"file": ("text.pdf", doc.tobytes())}
    )

    assert response.status_code == 200
    assert expected in response.text


def test_the_default_converter_is_listed_before_liteparse(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The UI makes the first route for a format the default and the rest checkboxes."""
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)

    routes = client.get("/api/formats").json()["byExtension"][".pdf"]

    markdown = [route["id"] for route in routes if route["ext"] == ".md" and not route["group"]]
    assert markdown == ["pdf->md", "pdf->md-liteparse"]


_HANDWRITING_CAPTION = "Used for pictures of handwriting"


@pytest.mark.parametrize("ext", [".jpg", ".jpeg", ".pdf"])
def test_the_handwriting_conversion_is_offered_for_jpg_jpeg_and_pdf(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, ext: str
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["gemma4:12b"])

    routes = client.get("/api/formats").json()["byExtension"][ext]

    route = next(t for t in routes if t["id"] == "handwriting->md")
    assert route["group"] == "llm"
    assert route["ext"] == ".md"
    assert route["caption"] == _HANDWRITING_CAPTION


def test_the_typed_pdf_and_handwriting_conversions_each_have_their_own_caption(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["gemma4:12b"])

    pdf_routes = {t["id"]: t for t in client.get("/api/formats").json()["byExtension"][".pdf"]}

    assert pdf_routes["pdf->md-local"]["caption"] == "Used for regular PDFs"
    assert pdf_routes["handwriting->md"]["caption"] == _HANDWRITING_CAPTION


def test_the_caption_is_still_sent_when_the_conversion_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The LLM column shows its buttons before a file is chosen, and when Ollama is off,
    so the caption can't depend on the conversion being runnable."""

    def raise_connection_error():
        raise requests.exceptions.ConnectionError()

    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", raise_connection_error)

    routes = client.get("/api/formats").json()["unavailable"][".jpg"]

    route = next(t for t in routes if t["id"] == "handwriting->md")
    assert route["caption"] == _HANDWRITING_CAPTION


def test_a_handwriting_conversion_without_a_model_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["gemma4:12b"])

    response = client.post(
        "/api/convert",
        data={"target": "handwriting->md"},
        files={"file": ("a.jpg", b"not really a jpg")},
    )
    assert response.status_code == 400
    assert "Pick a model" in response.json()["error"]


def test_a_handwriting_conversion_uses_the_model_the_user_chose(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["gemma4:12b"])
    calls: list[str] = []
    monkeypatch.setattr(
        server.llm_md,
        "convert_handwriting_to_markdown_local",
        lambda chosen, *_: calls.append(chosen) or "done",
    )

    client.post(
        "/api/convert",
        data={"target": "handwriting->md", "model": "gemma4:12b"},
        files={"file": ("a.jpg", b"not really a jpg")},
    )

    assert calls == ["gemma4:12b"]


@pytest.mark.usefixtures("ollama_reachable")
def test_cancelling_a_handwriting_conversion_returns_the_pages_finished(
    client: TestClient, jobs_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cancel flag the server patches on has to be the one llm_md's page loop reads,
    otherwise Cancel would silently do nothing for a handwritten PDF."""
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: ["gemma4:12b"])
    job_id = "cancel-handwriting-job"
    calls: list[str] = []

    def fake_convert_page(image_b64: str, model: str, prompt: str) -> str:
        calls.append(model)
        server._JOB_CANCEL[job_id].set()  # same event /api/convert/{job_id}/cancel sets
        return f"page {len(calls)}"

    monkeypatch.setattr(server.llm_md, "_convert_page_ollama", fake_convert_page)

    pdf_path = tmp_path / "notes.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_text((72, 72), "text")
    doc.save(pdf_path)
    doc.close()

    response = client.post(
        "/api/convert",
        data={"target": "handwriting->md", "model": "gemma4:12b", "job_id": job_id},
        files={"file": ("notes.pdf", pdf_path.read_bytes())},
    )

    assert response.status_code == 200
    assert response.content == b"page 1"
    assert len(calls) == 1


def test_the_handwriting_converters_progress_output_is_readable_as_a_percentage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pins the print in llm_md to the pattern /api/progress parses."""
    pdf = tmp_path / "two.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.new_page()
    doc.save(pdf)
    doc.close()

    server.llm_md._convert_pdf_pages(pdf, lambda image_b64, media_type: "text")

    assert server._latest_percent(capsys.readouterr().out) == 100


def test_a_video_conversion_uses_the_whisper_model_the_user_chose(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)
    calls: list[str] = []
    monkeypatch.setattr(
        server.mp4_md, "convert_mp4_to_markdown", lambda chosen, *_: calls.append(chosen) or "done"
    )

    client.post(
        "/api/convert",
        data={"target": "mp4->md", "model": "base"},
        files={"file": ("clip.mp4", b"not really an mp4")},
    )

    assert calls == ["base"]


def test_a_video_conversion_refuses_a_model_that_is_not_a_whisper_size(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)
    calls: list[str] = []
    monkeypatch.setattr(
        server.mp4_md, "convert_mp4_to_markdown", lambda chosen, *_: calls.append(chosen) or "done"
    )

    response = client.post(
        "/api/convert",
        data={"target": "mp4->md", "model": "gemma4:12b"},
        files={"file": ("clip.mp4", b"not really an mp4")},
    )

    assert response.status_code == 400
    assert "not a model this conversion can use" in response.json()["error"]
    assert calls == []


def test_the_video_converters_progress_output_is_readable_as_a_percentage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Pins the print in mp4_md to the pattern /api/progress parses."""
    server.mp4_md._report(42)

    assert server._latest_percent(capsys.readouterr().out) == 42


def test_local_models_flags_which_curated_models_are_downloaded(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server.llm_pdf_md, "OLLAMA_MODELS", ["curated:1b", "curated:2b"])
    monkeypatch.setattr(
        server.llm_pdf_md, "list_ollama_models", lambda: ["curated:2b", "other:3b"]
    )

    models = client.get("/api/local-models").json()["models"]

    assert models == [
        {"name": "curated:1b", "installed": False},
        {"name": "curated:2b", "installed": True},
    ]


def test_local_models_are_sorted_weakest_to_strongest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    curated = ["big:9b", "small:4b", "huge:12b", "unsized:latest", "tiny:1.8b"]
    monkeypatch.setattr(server.llm_pdf_md, "OLLAMA_MODELS", curated)
    monkeypatch.setattr(server.llm_pdf_md, "list_ollama_models", lambda: curated)

    names = [m["name"] for m in client.get("/api/local-models").json()["models"]]

    assert names == ["tiny:1.8b", "small:4b", "big:9b", "huge:12b", "unsized:latest"]


def test_cloud_models_lists_each_providers_models(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    body = client.get("/api/cloud-models").json()

    assert body == {
        "openai": {"models": list(server.llm_pdf_md.OPENAI_MODELS)},
        "anthropic": {"models": list(server.llm_pdf_md.ANTHROPIC_MODELS)},
    }


def test_a_provider_without_a_key_still_lists_its_models_with_the_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The picker greys these out and says why, so the models can't be dropped."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    body = client.get("/api/cloud-models").json()

    assert body["openai"]["models"] == list(server.llm_pdf_md.OPENAI_MODELS)
    assert body["openai"]["reason"] == "OPENAI_API_KEY is not set"
    assert "reason" not in body["anthropic"]


def test_the_latest_percent_is_the_last_progress_line_printed() -> None:
    output = "Converting a.pdf to md\nConverting page 1/4 (0%)\rConverting page 3/4 (50%)"

    assert server._latest_percent(output) == 50
    assert server._latest_percent("Converting a.pdf to md\n") is None


def test_progress_for_a_job_that_is_not_running_is_null(client: TestClient) -> None:
    assert client.get("/api/progress/no-such-job").json() == {"percent": None, "queued": False}


def test_progress_reads_the_output_of_a_running_job(client: TestClient) -> None:
    output = io.StringIO("Converting page 2/4 (25%)")

    with server.tracked("job-1", output):
        assert client.get("/api/progress/job-1").json() == {"percent": 25, "queued": False}

    assert client.get("/api/progress/job-1").json() == {"percent": None, "queued": False}


def test_cancelling_an_unknown_job_is_a_404(client: TestClient) -> None:
    response = client.post("/api/convert/no-such-job/cancel")
    assert response.status_code == 404


def test_cancelling_a_running_job_sets_its_flag(client: TestClient) -> None:
    with server.tracked("job-1", io.StringIO()) as cancel_event:
        assert not cancel_event.is_set()

        response = client.post("/api/convert/job-1/cancel")

        assert response.status_code == 200
        assert cancel_event.is_set()


def test_jobs_capturing_at_once_each_get_only_their_own_output() -> None:
    both_inside = threading.Barrier(2)
    buffers = {"a": io.StringIO(), "b": io.StringIO()}

    def run(name: str) -> None:
        with server.capture_output(buffers[name]):
            both_inside.wait(timeout=5)
            print(f"{name} out")
            print(f"{name} err", file=sys.stderr)
            both_inside.wait(timeout=5)

    threads = [threading.Thread(target=run, args=(name,)) for name in buffers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert buffers["a"].getvalue() == "a out\na err\n"
    assert buffers["b"].getvalue() == "b out\nb err\n"


def test_output_from_outside_a_job_is_not_captured_and_the_streams_are_restored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    streams_before = (sys.stdout, sys.stderr)
    buffer = io.StringIO()

    with server.capture_output(buffer):
        # An empty context is what code outside any job sees: no capture target is set.
        contextvars.Context().run(print, "elsewhere")

    assert buffer.getvalue() == ""
    assert capsys.readouterr().out == "elsewhere\n"
    assert (sys.stdout, sys.stderr) == streams_before


def test_the_local_converters_progress_output_is_readable_as_a_percentage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pins the print in llm_pdf_md to the pattern /api/progress parses."""
    pdf = tmp_path / "two.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.new_page()
    doc.save(pdf)
    doc.close()
    monkeypatch.setattr(
        server.llm_pdf_md, "_convert_page_ollama", lambda image_b64, model, prompt: "text"
    )

    server.llm_pdf_md._convert_pdf_local(pdf, "any:1b")

    assert server._latest_percent(capsys.readouterr().out) == 100


def test_an_empty_upload_is_rejected(client: TestClient, jobs_root: Path) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("a.csv", b"")},
    )
    assert response.status_code == 400
    assert "empty" in response.json()["error"]


def test_a_file_over_the_convert_limit_is_rejected(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("a.csv", b"a" * (1024 * 1024 + 1))},
    )
    assert response.status_code == 400
    assert "1 MB limit" in response.json()["error"]


def test_a_body_far_over_the_convert_limit_is_refused_before_it_is_read(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The overhead allowance is 1 MB, so 3 MB against a 1 MB limit is turned away by the
    Content-Length check rather than by staging the file. The convert route lets through
    the biggest limit any conversion has, so the video one comes down too."""
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)
    monkeypatch.setattr(server, "MAX_VIDEO_BYTES", 1024 * 1024)
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("a.csv", b"a" * (3 * 1024 * 1024))},
    )
    assert response.status_code == 413
    assert "1 MB limit" in response.json()["error"]


def test_a_video_over_the_convert_limit_is_taken(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)
    monkeypatch.setattr(server, "MAX_VIDEO_BYTES", 10 * 1024 * 1024)

    def fake_convert(model: str, input_dir: Path, output_dir: Path, should_cancel: object) -> str:
        (Path(output_dir) / "clip.md").write_text("done")
        return "ok"

    monkeypatch.setattr(server.mp4_md, "convert_mp4_to_markdown", fake_convert)

    response = client.post(
        "/api/convert",
        data={"target": "mp4->md", "model": "base"},
        files={"file": ("clip.mp4", b"a" * (2 * 1024 * 1024))},
    )

    assert response.status_code == 200
    assert response.content == b"done"


def test_a_powerpoint_over_the_convert_limit_is_taken(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)

    def fake_convert(input_dir: Path, output_dir: Path) -> str:
        (Path(output_dir) / "deck.md").write_text("done")
        return "ok"

    monkeypatch.setattr(server.pptx_md, "convert_pptx_to_markdown", fake_convert)

    response = client.post(
        "/api/convert",
        data={"target": "pptx->md"},
        files={"file": ("deck.pptx", b"a" * (2 * 1024 * 1024))},
    )

    assert response.status_code == 200
    assert response.content == b"done"


def test_a_video_over_the_video_limit_is_rejected(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(server.DEPS, "tesseract", lambda: True)
    monkeypatch.setattr(server, "MAX_VIDEO_BYTES", 1024 * 1024)

    response = client.post(
        "/api/convert",
        data={"target": "mp4->md", "model": "base"},
        files={"file": ("clip.mp4", b"a" * (1024 * 1024 + 1))},
    )

    assert response.status_code == 400
    assert "1 MB limit" in response.json()["error"]


def test_the_video_limit_does_not_loosen_the_limit_for_other_files(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The convert route lets a video-sized body through, so the handler has to be the one
    that turns a big CSV away."""
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)
    monkeypatch.setattr(server, "MAX_VIDEO_BYTES", 10 * 1024 * 1024)

    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("a.csv", b"a" * (2 * 1024 * 1024))},
    )

    assert response.status_code == 400
    assert "1 MB limit" in response.json()["error"]


@pytest.mark.parametrize(
    ("size", "label"),
    [(100 * 1024**2, "100 MB"), (1024**3, "1 GB"), (5 * 1024**3, "5 GB"), (1536 * 1024**2, "1536 MB")],
)
def test_a_limit_reads_in_gigabytes_only_when_it_is_a_whole_number_of_them(
    size: int, label: str
) -> None:
    assert server._size_label(size) == label


def test_combine_takes_more_than_the_convert_limit(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combine has its own, bigger limit, so a request the convert limit would turn away
    still goes through."""
    monkeypatch.setattr(server, "MAX_CONVERT_BYTES", 1024 * 1024)
    chunk = b"a" * (3 * 1024 * 1024 // 2)
    response = client.post(
        "/api/combine",
        files=[("files", ("one.txt", chunk)), ("files", ("two.txt", chunk))],
    )
    assert response.status_code == 200


def test_an_upload_with_an_empty_filename_never_reaches_the_handler(
    client: TestClient,
) -> None:
    """FastAPI's own validation rejects this one before any of server.py runs."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("", b"a\n1\n")},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("filename", ["/", "."])
def test_a_filename_that_is_only_path_is_rejected(
    client: TestClient, filename: str
) -> None:
    """These do reach the handler, and Path(name).name reduces both to nothing. This
    is the guard that catches what FastAPI's validation lets through."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": (filename, b"a\n1\n")},
    )
    assert response.status_code == 400
    assert "No filename" in response.json()["error"]


# Conversions that should work


def test_an_image_conversion_is_given_the_job_folders(
    client: TestClient, jobs_root: Path, tmp_path: Path
) -> None:
    """The image converters take their folders as arguments, so the server hands them the
    job's folders directly instead of patching module globals."""
    image = tmp_path / "photo.jpg"
    Image.new("RGB", (8, 8), "red").save(image)

    response = client.post(
        "/api/convert",
        data={"target": "jpg->png"},
        files={"file": ("photo.jpg", image.read_bytes())},
    )

    assert response.status_code == 200
    assert response.content.startswith(b"\x89PNG")


def test_conversions_past_the_limit_wait_for_a_free_slot(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = 2
    monkeypatch.setattr(server, "_JOB_SLOTS", threading.BoundedSemaphore(slots))
    release = threading.Event()
    counts = threading.Lock()
    running = peak = 0

    def convert_slowly(input_dir: Path, output_dir: Path) -> str:
        nonlocal running, peak
        with counts:
            running += 1
            peak = max(peak, running)
        # Outlasts the 5 second wait below, so a failure there reports the real count.
        release.wait(timeout=10)
        with counts:
            running -= 1
        (Path(output_dir) / "data.xlsx").write_bytes(b"x")
        return "Converted 1 file(s)"

    monkeypatch.setattr(server.csv_xlsx, "convert_csv_to_xlsx", convert_slowly)
    job_ids = [f"job-{n}" for n in range(slots + 2)]
    statuses: list[int] = []

    def post(job_id: str) -> None:
        response = client.post(
            "/api/convert",
            data={"target": "csv->xlsx", "job_id": job_id},
            files={"file": ("data.csv", b"a\n1\n")},
        )
        statuses.append(response.status_code)

    threads = [threading.Thread(target=post, args=(job_id,)) for job_id in job_ids]
    for thread in threads:
        thread.start()
    try:
        deadline = time.monotonic() + 5
        while True:
            queued = [j for j in job_ids if client.get(f"/api/progress/{j}").json()["queued"]]
            waiting = len(job_ids) - slots
            if (running == slots and len(queued) == waiting) or time.monotonic() > deadline:
                break
            time.sleep(0.01)
        assert running == slots
        assert len(queued) == waiting
    finally:
        release.set()
        for thread in threads:
            thread.join()

    assert peak == slots
    assert statuses == [200] * len(job_ids)


def test_cancelling_a_queued_conversion_stops_it_before_it_runs(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "_JOB_SLOTS", threading.BoundedSemaphore(1))
    release = threading.Event()
    runs: list[str] = []

    def convert_slowly(input_dir: Path, output_dir: Path) -> str:
        runs.append("ran")
        release.wait(timeout=10)
        (Path(output_dir) / "data.xlsx").write_bytes(b"x")
        return "Converted 1 file(s)"

    monkeypatch.setattr(server.csv_xlsx, "convert_csv_to_xlsx", convert_slowly)
    responses: dict[str, Any] = {}

    def post(job_id: str) -> None:
        responses[job_id] = client.post(
            "/api/convert",
            data={"target": "csv->xlsx", "job_id": job_id},
            files={"file": ("data.csv", b"a\n1\n")},
        )

    def wait_until(condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert condition()

    running_job = threading.Thread(target=post, args=("running",))
    queued_job = threading.Thread(target=post, args=("queued",))
    running_job.start()
    try:
        wait_until(lambda: runs == ["ran"])
        queued_job.start()
        wait_until(lambda: client.get("/api/progress/queued").json()["queued"])

        cancel = client.post("/api/convert/queued/cancel")
    finally:
        release.set()
        running_job.join()
        if queued_job.is_alive():
            queued_job.join()

    assert cancel.status_code == 200
    assert responses["running"].status_code == 200
    assert responses["queued"].status_code == 409
    assert responses["queued"].json()["error"] == "Conversion cancelled."
    assert runs == ["ran"]


def test_json_and_toon_convert_both_ways_through_the_api(
    client: TestClient, jobs_root: Path
) -> None:
    routes = client.get("/api/formats").json()["byExtension"]
    assert "json->toon" in {route["id"] for route in routes[".json"]}
    assert "toon->json" in {route["id"] for route in routes[".toon"]}

    to_toon = client.post(
        "/api/convert",
        data={"target": "json->toon"},
        files={"file": ("data.json", b'{"a": 1}')},
    )
    assert to_toon.status_code == 200
    assert 'filename="data.toon"' in to_toon.headers["content-disposition"]
    assert to_toon.content == b"a: 1\n"

    back = client.post(
        "/api/convert",
        data={"target": "toon->json"},
        files={"file": ("data.toon", to_toon.content)},
    )
    assert back.status_code == 200
    assert json.loads(back.content) == {"a": 1}


def test_a_toon_table_converts_to_a_markdown_table_through_the_api(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "toon->md"},
        files={"file": ("users.toon", b"users[1]{id,name}:\n  1,Ana\n")},
    )

    assert response.status_code == 200
    assert 'filename="users.md"' in response.headers["content-disposition"]
    assert "| id | name |\n| --- | --- |\n| 1 | Ana |" in response.text


def test_a_markdown_table_converts_to_toon_through_the_api(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "md->toon"},
        files={"file": ("users.md", b"# users\n\n| id | name |\n| --- | --- |\n| 1 | Ana |\n")},
    )

    assert response.status_code == 200
    assert 'filename="users.toon"' in response.headers["content-disposition"]
    assert response.content == b"users[1]{id,name}:\n  1,Ana\n"


def test_a_markdown_file_with_no_table_is_refused_with_the_reason(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "md->toon"},
        files={"file": ("notes.md", b"# Notes\n\nJust prose.\n")},
    )

    assert response.status_code == 400
    assert "produced no output" in response.json()["error"]
    assert "no tables found" in response.json()["hint"]


def test_a_pdf_table_converts_to_toon_through_the_api(
    client: TestClient, jobs_root: Path, tmp_path: Path
) -> None:
    source = tmp_path / "users.toon"
    source.write_text("users[1]{id,name}:\n  1,Ana\n", encoding="utf-8")
    pdf = tmp_path / "users.pdf"
    server.toon_pdf.toon_to_pdf(source, pdf)

    response = client.post(
        "/api/convert",
        data={"target": "pdf->toon"},
        files={"file": ("users.pdf", pdf.read_bytes())},
    )

    assert response.status_code == 200
    assert 'filename="users.toon"' in response.headers["content-disposition"]
    assert response.content == b"[1]{id,name}:\n  1,Ana\n"


def test_a_toon_file_converts_to_a_pdf_through_the_api(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "toon->pdf"},
        files={"file": ("users.toon", b"users[1]{id,name}:\n  1,Ana\n")},
    )

    assert response.status_code == 200
    assert 'filename="users.pdf"' in response.headers["content-disposition"]
    with fitz.open(stream=response.content, filetype="pdf") as doc:
        assert "Ana" in doc[0].get_text()


def test_a_conversion_returns_the_converted_file(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("data.csv", b"code,price\n007,15\n")},
    )

    assert response.status_code == 200
    assert 'filename="data.xlsx"' in response.headers["content-disposition"]

    df = pd.read_excel(io.BytesIO(response.content), dtype=str)
    assert df.to_dict("list") == {"code": ["007"], "price": ["15"]}


def test_an_uppercase_extension_is_accepted(client: TestClient, jobs_root: Path) -> None:
    """The handler lowercases the extension on the way in, because the batch converters
    glob lowercase-only patterns."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("DATA.CSV", b"a\n1\n")},
    )

    assert response.status_code == 200
    assert 'filename="DATA.xlsx"' in response.headers["content-disposition"]


def test_directory_components_are_stripped_from_the_filename(
    client: TestClient, jobs_root: Path
) -> None:
    """The upload name is user-controlled and reaches the filesystem, so anything that
    looks like a path has to be reduced to a bare name."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("../../escaped.csv", b"a\n1\n")},
    )

    assert response.status_code == 200
    assert 'filename="escaped.xlsx"' in response.headers["content-disposition"]
    assert ".." not in response.headers["content-disposition"]


@pytest.mark.parametrize(
    ("upload_name", "download_name"),
    [(".notes.csv", ".notes.xlsx"), ("..csv", "..xlsx")],
    ids=["leading-dot", "only-dots"],
)
def test_a_filename_starting_with_a_dot_is_converted(
    client: TestClient, jobs_root: Path, upload_name: str, download_name: str
) -> None:
    """The converters skip hidden files when they look for input, so an upload staged
    under its dotted name used to fail with "No CSV files found in input folder"."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": (upload_name, b"a\n1\n")},
    )

    assert response.status_code == 200
    assert f'filename="{download_name}"' in response.headers["content-disposition"]
    assert pd.read_excel(io.BytesIO(response.content))["a"].tolist() == [1]


@pytest.mark.parametrize(
    ("upload_name", "encoded_name"),
    [
        ("Screenshot 7.52.32 PM.csv", "Screenshot%207.52.32%E2%80%AFPM.xlsx"),
        ("画像.csv", "%E7%94%BB%E5%83%8F.xlsx"),
    ],
    ids=["macos-screenshot-narrow-space", "japanese"],
)
def test_a_filename_outside_latin_1_is_converted_and_kept(
    client: TestClient, jobs_root: Path, upload_name: str, encoded_name: str
) -> None:
    """Header values go out as latin-1, so the raw name used to crash the response with a
    500. The real name now travels percent-encoded in `filename*`, next to an ASCII fallback."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": (upload_name, b"a\n1\n")},
    )

    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert 'filename="' in disposition
    assert f"filename*=UTF-8''{encoded_name}" in disposition


def test_the_download_header_escapes_quotes_and_stays_ascii() -> None:
    header = server._content_disposition('a "b"\\c; d .pdf')

    assert header.isascii()
    assert 'filename="a \\"b\\"\\\\c; d_.pdf"' in header
    assert "filename*=UTF-8''a%20%22b%22%5Cc%3B%20d%E2%80%AF.pdf" in header


def test_several_output_files_come_back_as_a_zip(
    client: TestClient, jobs_root: Path
) -> None:
    """A multi-sheet workbook now produces one CSV per sheet, and the handler packs a
    multi-file result into a zip rather than picking one arbitrarily."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer) as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="First", index=False)
        pd.DataFrame({"b": [2]}).to_excel(writer, sheet_name="Second", index=False)

    response = client.post(
        "/api/convert",
        data={"target": "xlsx->csv"},
        files={"file": ("book.xlsx", buffer.getvalue())},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert 'filename="book.zip"' in response.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert sorted(archive.namelist()) == ["book_First.csv", "book_Second.csv"]


def test_a_single_output_file_is_returned_as_itself(
    client: TestClient, jobs_root: Path
) -> None:
    buffer = io.BytesIO()
    pd.DataFrame({"a": [1]}).to_excel(buffer, index=False)

    response = client.post(
        "/api/convert",
        data={"target": "xlsx->csv"},
        files={"file": ("book.xlsx", buffer.getvalue())},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.content.decode() == "a\n1\n"


# Isolation


def test_the_scratch_workspace_is_removed_after_a_request(
    client: TestClient, jobs_root: Path
) -> None:
    client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("data.csv", b"a\n1\n")},
    )
    assert list(jobs_root.iterdir()) == []


def test_the_scratch_workspace_is_removed_after_a_zipped_result(
    client: TestClient, jobs_root: Path
) -> None:
    """The zip is written into the job dir now, so it has to go with it (#52)."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer) as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="First", index=False)
        pd.DataFrame({"b": [2]}).to_excel(writer, sheet_name="Second", index=False)

    response = client.post(
        "/api/convert",
        data={"target": "xlsx->csv"},
        files={"file": ("book.xlsx", buffer.getvalue())},
    )

    assert response.status_code == 200
    assert list(jobs_root.iterdir()) == []


def test_the_scratch_workspace_is_removed_after_a_combine(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/combine",
        files=[("files", ("a.txt", b"one\n")), ("files", ("b.txt", b"two\n"))],
    )

    assert response.status_code == 200
    assert b"one" in response.content and b"two" in response.content
    assert list(jobs_root.iterdir()) == []


def test_a_result_is_sent_with_its_length(client: TestClient, jobs_root: Path) -> None:
    """Streamed from disk, so the browser still learns the size up front."""
    response = client.post(
        "/api/convert",
        data={"target": "csv->md"},
        files={"file": ("data.csv", b"a,b\n1,2\n")},
    )

    assert response.status_code == 200
    assert int(response.headers["content-length"]) == len(response.content)


def test_the_result_file_is_cleaned_up_when_sending_it_fails(tmp_path: Path) -> None:
    """A browser that goes away mid-download makes send() raise. The job dir must still
    be deleted, not left until the next server start."""
    import asyncio

    result = tmp_path / "result.bin"
    result.write_bytes(b"x" * 200_000)
    cleaned = []

    async def receive() -> dict:
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body":
            raise OSError("client went away")

    response = server._StreamedFile(result, lambda: cleaned.append(True))
    scope = {"type": "http", "method": "GET", "headers": [], "path": "/"}

    # Starlette before 1.0 lets the error through, later versions swallow it as a disconnect
    try:
        asyncio.run(response(scope, receive, send))
    except OSError:
        pass

    assert cleaned == [True]


def test_the_scratch_workspace_is_removed_after_a_failure(
    client: TestClient, jobs_root: Path
) -> None:
    """job_workspace cleans up in a finally, so a conversion that raises must not leave
    the upload sitting on disk."""
    response = client.post(
        "/api/convert",
        data={"target": "xlsx->csv"},
        files={"file": ("book.xlsx", b"this is not a workbook")},
    )

    assert response.status_code == 400
    assert list(jobs_root.iterdir()) == []


def test_a_conversion_does_not_touch_the_real_input_folder(
    client: TestClient, jobs_root: Path
) -> None:
    """The whole point of the sandbox: the batch converters process everything in
    their input folder, so a request must never point them at backend/input."""
    input_dir = server.BACKEND / "input"  # gitignored, so absent on a fresh clone

    def names() -> list[str]:
        return sorted(p.name for p in input_dir.iterdir()) if input_dir.is_dir() else []

    before = names()

    client.post(
        "/api/convert",
        data={"target": "csv->xlsx"},
        files={"file": ("data.csv", b"a\n1\n")},
    )

    assert names() == before


def _pdf_bytes(pages: int, password: str | None = None) -> bytes:
    doc = fitz.open()
    for number in range(1, pages + 1):
        doc.new_page().insert_text((72, 72), f"page {number}")
    if password:
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw=password)
    return doc.tobytes()


# Page range


@pytest.mark.parametrize(
    ("pages", "name", "expected"),
    [
        ("3-5", "report_pages3-5.docx", ["page 3", "page 4", "page 5"]),
        (" 6, 1,1-2 ", "report_pages6,1,1-2.docx", ["page 1", "page 2", "page 6"]),
        ("10", "report_page10.docx", ["page 10"]),
        (" ", "report.docx", [f"page {n}" for n in range(1, 11)]),
    ],
)
def test_the_converter_is_given_only_the_picked_pages(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch,
    pages: str, name: str, expected: list[str],
) -> None:
    seen: list[str] = []

    def fake_convert(input_dir: Path, output_dir: Path) -> None:
        with fitz.open(input_dir / "report.pdf") as doc:
            seen.extend(page.get_text().strip() for page in doc)
        (output_dir / "report.docx").write_bytes(b"x")

    monkeypatch.setattr(server.pdf_docx, "convert_pdf_to_docx", fake_convert)

    response = client.post(
        "/api/convert",
        data={"target": "pdf->docx", "pages": pages},
        files={"file": ("report.pdf", _pdf_bytes(10))},
    )

    assert response.status_code == 200
    assert seen == expected
    assert f'filename="{name}"' in response.headers["content-disposition"]


def test_picked_page_images_keep_their_original_page_numbers(
    client: TestClient, jobs_root: Path
) -> None:
    response = client.post(
        "/api/convert",
        data={"target": "pdf->jpg", "pages": "3-4,9"},
        files={"file": ("report.pdf", _pdf_bytes(10))},
    )

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == ["report_page3.jpg", "report_page4.jpg", "report_page9.jpg"]


@pytest.mark.parametrize(
    ("filename", "target", "pages", "message"),
    [
        ("a.pdf", "pdf->docx", "0", "not a page range"),
        ("a.pdf", "pdf->docx", "5-3", "not a page range"),
        ("a.pdf", "pdf->docx", "abc", "not a page range"),
        ("a.pdf", "pdf->docx", "1,", "not a page range"),
        ("a.pdf", "pdf->docx", "9-11", "no page 11"),
        ("a.txt", "txt->pdf", "1", "Only a PDF"),
    ],
)
def test_a_bad_page_range_is_refused_before_converting(
    client: TestClient, jobs_root: Path, monkeypatch: pytest.MonkeyPatch,
    filename: str, target: str, pages: str, message: str,
) -> None:
    def must_not_run(*args: Any) -> None:
        pytest.fail("the converter ran")

    monkeypatch.setattr(server.pdf_docx, "convert_pdf_to_docx", must_not_run)

    response = client.post(
        "/api/convert",
        data={"target": target, "pages": pages},
        files={"file": (filename, _pdf_bytes(10))},
    )

    assert response.status_code == 400
    assert message in response.json()["error"]


# Cost estimate


def test_the_estimate_counts_only_the_picked_pages(client: TestClient, jobs_root: Path) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": "pdf->md-ai", "model": "gpt-4o", "pages": "2-3"},
        files={"file": ("report.pdf", _pdf_bytes(10))},
    )

    low, high = server.cost_estimate.estimate("gpt-4o", 2)
    assert response.json() == {"pages": 2, "low": low, "high": high}


def test_the_estimate_counts_the_pages_of_a_pdf(client: TestClient, jobs_root: Path) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": "pdf->md-ai", "model": "gpt-4o"},
        files={"file": ("report.pdf", _pdf_bytes(3))},
    )

    assert response.status_code == 200
    low, high = server.cost_estimate.estimate("gpt-4o", 3)
    assert response.json() == {"pages": 3, "low": low, "high": high}


def test_a_handwriting_photo_is_estimated_as_one_handwritten_page(client: TestClient) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": "handwriting->md-claude", "model": "claude-sonnet-5"},
        files={"file": ("notes.jpg", b"not read, a JPG is one page")},
    )

    low, high = server.cost_estimate.estimate("claude-sonnet-5", 1, handwriting=True)
    assert response.json() == {"pages": 1, "low": low, "high": high}


@pytest.mark.parametrize("target", ["pdf->md-local", "pdf->md", "no-such-target"])
def test_a_conversion_that_costs_nothing_gets_no_estimate(client: TestClient, target: str) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": target, "model": "gpt-4o"},
        files={"file": ("a.pdf", _pdf_bytes(1))},
    )

    assert response.status_code == 400
    assert "costs money" in response.json()["error"]


def test_the_estimate_refuses_a_model_the_route_does_not_offer(client: TestClient) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": "pdf->md-claude", "model": "gpt-4o"},
        files={"file": ("a.pdf", _pdf_bytes(1))},
    )

    assert response.status_code == 400
    assert "not a model" in response.json()["error"]


@pytest.mark.parametrize(
    ("upload", "message"),
    [(_pdf_bytes(1, password="secret"), "password protected"), (b"%PDF-1.4 junk", "could not be read")],
    ids=["password", "broken"],
)
def test_the_estimate_explains_a_pdf_it_cannot_open(
    client: TestClient, jobs_root: Path, upload: bytes, message: str
) -> None:
    response = client.post(
        "/api/estimate",
        data={"target": "pdf->md-ai", "model": "gpt-4o"},
        files={"file": ("a.pdf", upload)},
    )

    assert response.status_code == 400
    assert message in response.json()["error"]
