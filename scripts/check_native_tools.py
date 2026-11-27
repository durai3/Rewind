#!/usr/bin/env python3
"""Live check of native tool calling against a real provider and model.

    python3 scripts/check_native_tools.py                          # Ollama qwen3:8b
    python3 scripts/check_native_tools.py --provider ollama --model llama3.1:8b
    python3 scripts/check_native_tools.py --provider openai --model gpt-4o-mini
    python3 scripts/check_native_tools.py --provider gemini --model gemini-2.5-flash
    python3 scripts/check_native_tools.py --compare                # also run the text protocol

One SwarmAgent per probe is asked to call a tool, with ``tool_calling="native"``:

* ``lookup``: a one-argument lookup (``lookup_order_status(order_id)``).
* ``code``: a code-writing call (``write_file(path, content)``) whose content is
  a multi-line Python module. This is the call the TOOL_CALL text protocol
  was fragile on, since the model must escape newlines and quotes inside a
  JSON string by hand.

A probe passes when the call arrives through the provider's function-calling
API (its ``tool.call`` span has ``call_format="native"``), the tool runs, and
the arguments are right (for ``code``: the content compiles and spans several
lines). ``--compare`` runs the same probes with the text protocol, for
reference only: it never changes the exit code.

Exit codes: 0 every native probe passed; 1 a probe failed or the provider
call failed; 2 usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

try:
    import agent_bench  # noqa: F401
except ModuleNotFoundError:  # running from a checkout without `pip install -e .`
    sys.path.insert(0, str(ROOT / "src"))

from agent_bench.agent import AgentMessage, SwarmAgent, describe_tools  # noqa: E402
from agent_bench.config import (  # noqa: E402
    DEFAULT_OLLAMA_URL,
    AgentExecutionParams,
    AgentProfile,
    ToolCallingMode,
)
from agent_bench.env import load_env_file  # noqa: E402
from agent_bench.llm import (  # noqa: E402
    BaseLLMProvider,
    GeminiLLMProvider,
    LLMProviderError,
    OllamaLLMProvider,
    OpenAICompatibleProvider,
)
from agent_bench.telemetry import init_telemetry  # noqa: E402

DEFAULT_MODELS = {"ollama": "qwen3:8b", "openai": "gpt-4o-mini", "gemini": "gemini-2.5-flash"}
ORDER_ID = "A-1001"
ORDER_STATUS = "SHIPPED-7F3A"
CODE_PATH = "app/mathutil.py"


def lookup_order_status(order_id: str) -> str:
    """Return the shipping status of an order."""
    return json.dumps({"order_id": order_id, "status": ORDER_STATUS})


class _Workspace:
    """An in-memory file store standing in for a sandbox's write_file tool."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}

    def write_file(self, path: str, content: str) -> str:
        """Write a file in the workspace, replacing it if it exists."""
        self.files[path] = content
        return f"wrote {path} ({len(content)} chars, {content.count(chr(10)) + 1} lines)"


@dataclass(frozen=True)
class Probe:
    name: str
    task: str
    tool: str
    # (ok, detail) for the arguments the tool was called with.
    verify: Callable[[dict[str, Any]], tuple[bool, str]]


def _verify_lookup(args: dict[str, Any]) -> tuple[bool, str]:
    got = args.get("order_id")
    return got == ORDER_ID, f"order_id={got!r}"


def _verify_code(args: dict[str, Any]) -> tuple[bool, str]:
    content = args.get("content")
    if not isinstance(content, str):
        return False, f"content is {type(content).__name__}, not a string"
    lines = content.count("\n") + 1
    try:
        compile(content, CODE_PATH, "exec")
    except SyntaxError as exc:
        return False, f"content does not compile: {exc.msg} (line {exc.lineno})"
    ok = lines >= 3 and "def " in content and args.get("path") == CODE_PATH
    return ok, f"path={args.get('path')!r}, {lines} lines, compiles"


PROBES = (
    Probe(
        "lookup",
        f"Use the lookup_order_status tool to look up order {ORDER_ID}.",
        "lookup_order_status",
        _verify_lookup,
    ),
    Probe(
        "code",
        f"Use the write_file tool to create {CODE_PATH}: a Python module with a "
        "docstring and two functions, add(a, b) and clamp(x, lo, hi), each with a "
        "docstring. Write the complete file in a single write_file call.",
        "write_file",
        _verify_code,
    ),
)


def build_provider(provider: str, model: str, args: argparse.Namespace) -> BaseLLMProvider:
    if provider == "ollama":
        return OllamaLLMProvider(model, base_url=args.ollama_url, timeout=args.timeout)
    if provider == "openai":
        return OpenAICompatibleProvider(model, base_url=args.base_url, timeout=args.timeout)
    return GeminiLLMProvider(model, timeout=args.timeout)


async def run_probe(
    probe: Probe, llm: BaseLLMProvider, mode: ToolCallingMode, db: Path
) -> tuple[bool, list[str]]:
    """Run one probe; return (passed, report lines)."""
    workspace = _Workspace()
    tools = {"lookup_order_status": lookup_order_status, "write_file": workspace.write_file}
    profile = AgentProfile(
        agent_id=f"CHECK-{mode.upper()}-{probe.name.upper()}",
        role_persona="You are a precise engineering assistant that uses tools when asked.",
        execution_parameters=AgentExecutionParams(temperature=0.0, max_output_tokens=1024),
        assigned_tools=list(tools),
    )
    native = mode == "native"
    tracer_provider = init_telemetry(db)
    try:
        agent = SwarmAgent(
            profile,
            llm,
            system_prompt=f"{profile.role_persona}\n\n{describe_tools(tools, native=native)}",
            tools=tools,
            tracer=tracer_provider.get_tracer("agent_bench"),
            tool_calling=mode,
        )
        reply: AgentMessage = await agent.act(probe.task, run_id=f"native-check-{probe.name}")
    finally:
        tracer_provider.shutdown()
    with closing(sqlite3.connect(db)) as conn:
        spans = [
            json.loads(row[0])
            for row in conn.execute(
                "SELECT attributes_json FROM spans WHERE name = 'tool.call' AND "
                "json_extract(attributes_json, '$.agent_id') = ?",
                (profile.agent_id,),
            )
        ]

    lines = [
        f"{reply.latency_ms:,.0f} ms, {reply.prompt_tokens} prompt + "
        f"{reply.completion_tokens} completion tokens ({reply.model})"
    ]
    calls = [c for c in reply.tool_calls if c.tool == probe.tool]
    ok_call = next((c for c in calls if c.ok), None)
    formats = sorted({s.get("call_format", "?") for s in spans})
    expected_format = "native" if native else None
    format_ok = bool(spans) and (expected_format is None or expected_format in formats)
    args_ok, detail = probe.verify(ok_call.args) if ok_call else (False, "no successful call")
    checks = [
        (bool(calls), f"model called {probe.tool} ({len(reply.tool_calls)} call(s) in all)"),
        (format_ok, f"tool.call span format: {', '.join(formats) or '-'}"),
        (ok_call is not None, f"{probe.tool} executed"),
        (args_ok, f"arguments: {detail}"),
    ]
    lines += [f"[{'PASS' if ok else 'FAIL'}] {label}" for ok, label in checks]
    if not calls:
        first = (reply.content.strip().splitlines() or ["(empty reply)"])[0]
        lines.append(f"model output: {first[:160]}")
    for call in reply.tool_calls:
        if not call.ok:
            lines.append(f"failed call {call.tool}: {call.output[:160]}")
    return all(ok for ok, _ in checks), lines


async def run_checks(args: argparse.Namespace) -> int:
    modes: list[ToolCallingMode] = ["native", "text"] if args.compare else ["native"]
    results: dict[tuple[str, str], bool] = {}
    with tempfile.TemporaryDirectory(prefix="agent_bench_native_check_") as scratch:
        db = Path(scratch) / "native_check.db"
        try:
            async with build_provider(args.provider, args.model, args) as llm:
                for mode in modes:
                    for probe in PROBES:
                        print(f"{mode} / {probe.name}:", flush=True)
                        passed, lines = await run_probe(probe, llm, mode, db)
                        results[(mode, probe.name)] = passed
                        for line in lines:
                            print(f"   {line}")
        except LLMProviderError as exc:
            print(f"[FAIL] {args.provider} call failed: {exc}")
            return 1
        except ValueError as exc:  # e.g. tool_calling="native" on an unsupported provider
            print(f"[FAIL] {exc}")
            return 1

    print("Summary")
    for (mode, name), passed in results.items():
        note = "" if mode == "native" else " (reference only)"
        print(f"   [{'PASS' if passed else 'FAIL'}] {mode:<6} {name}{note}")
    native_ok = all(passed for (mode, _), passed in results.items() if mode == "native")
    verdict = "PASSED" if native_ok else "FAILED"
    print(f"Native tool calling {verdict}: {args.provider} / {args.model}")
    return 0 if native_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check native (function-calling API) tool calls against a live model."
    )
    parser.add_argument("--provider", choices=("ollama", "openai", "gemini"), default="ollama")
    parser.add_argument("--model", default=None, help="model to test (default per provider)")
    parser.add_argument(
        "--ollama-url",
        default=(
            os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL
        ),
    )
    parser.add_argument(
        "--base-url", default=None, help="OpenAI-compatible endpoint (default $OPENAI_BASE_URL)"
    )
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds per LLM call")
    parser.add_argument(
        "--compare", action="store_true", help="also run the probes with the text protocol"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_file(ROOT / ".env")  # before parsing: --ollama-url defaults read the environment
    args = build_parser().parse_args(argv)
    if args.ollama_url and "://" not in args.ollama_url:  # OLLAMA_HOST is often host:port
        args.ollama_url = f"http://{args.ollama_url}"
    args.model = args.model or DEFAULT_MODELS[args.provider]
    print(f"Native tool-calling check: {args.provider} / {args.model}")
    return asyncio.run(run_checks(args))


if __name__ == "__main__":
    raise SystemExit(main())
