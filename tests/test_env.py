"""`.env` loading and Gemini model discovery (Phase 1.1)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from agent_bench.env import load_env_file, parse_env
from agent_bench.llm import LLMProviderError, list_gemini_models

ROOT = Path(__file__).resolve().parents[1]


def test_parse_env_handles_common_syntax() -> None:
    text = "\n".join(
        [
            "# comment",
            "",
            "PLAIN=value",
            "export EXPORTED=yes",
            "SPACED = padded  ",
            "SINGLE='keep # this'",
            'DOUBLE="line\\nbreak \\"q\\""',
            "INLINE=abc # trailing comment",
            "HASH_IN_VALUE=abc#def",
            "EMPTY=",
            "not a valid line",
            "1BAD=x",
        ]
    )
    assert parse_env(text) == {
        "PLAIN": "value",
        "EXPORTED": "yes",
        "SPACED": "padded",
        "SINGLE": "keep # this",
        "DOUBLE": 'line\nbreak "q"',
        "INLINE": "abc",
        "HASH_IN_VALUE": "abc#def",
        "EMPTY": "",
    }


def test_load_env_file_never_overrides_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text("AB_TEST_NEW=from_file\nAB_TEST_SET=from_file\nAB_TEST_EMPTY=\n")
    monkeypatch.setenv("AB_TEST_SET", "from_shell")
    monkeypatch.delenv("AB_TEST_NEW", raising=False)
    monkeypatch.delenv("AB_TEST_EMPTY", raising=False)

    applied = load_env_file(env)

    assert applied == {"AB_TEST_NEW": "from_file"}
    assert os.environ["AB_TEST_SET"] == "from_shell"
    assert "AB_TEST_EMPTY" not in os.environ
    monkeypatch.delenv("AB_TEST_NEW")


def test_load_env_file_override_and_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text("AB_TEST_SET=from_file\n")
    monkeypatch.setenv("AB_TEST_SET", "from_shell")
    assert load_env_file(env, override=True) == {"AB_TEST_SET": "from_file"}
    assert os.environ["AB_TEST_SET"] == "from_file"
    assert load_env_file(tmp_path / "missing.env") == {}


def test_env_example_has_no_values_that_mask_the_shell() -> None:
    # A fresh `cp .env.example .env` must not set anything: every key is empty
    # or commented out, so the file never shadows an exported secret.
    values = parse_env((ROOT / ".env.example").read_text())
    assert "GEMINI_API_KEY" in values
    assert all(value == "" for value in values.values())


async def test_list_gemini_models_pages_and_filters() -> None:
    seen: list[httpx.Request] = []

    def model(name: str, method: str = "generateContent") -> dict[str, object]:
        return {"name": f"models/{name}", "supportedGenerationMethods": [method]}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "pageToken" not in request.url.params:
            body = {
                "models": [model("gemini-x-pro"), model("embedding-y", "embedContent")],
                "nextPageToken": "p2",
            }
        else:
            body = {"models": [model("gemini-x-flash")]}
        return httpx.Response(200, text=json.dumps(body))

    models = await list_gemini_models("k", transport=httpx.MockTransport(handler))

    assert models == ["gemini-x-flash", "gemini-x-pro"]
    assert all(r.headers["x-goog-api-key"] == "k" for r in seen)
    assert all("key" not in r.url.params for r in seen)  # never in the URL


async def test_list_gemini_models_surfaces_auth_errors() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(403, text='{"error": "API key not valid"}')
    )
    with pytest.raises(LLMProviderError, match="HTTP 403.*API key not valid"):
        await list_gemini_models("bad", transport=transport)
