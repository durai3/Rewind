#!/usr/bin/env python3
"""Preflight for real-LLM sweeps: run this before starting a multi-hour batch.

    python3 scripts/preflight_real_run.py                    # auto-pick a provider
    python3 scripts/preflight_real_run.py --provider ollama --model llama3.1:8b
    python3 scripts/preflight_real_run.py --provider openai --model gpt-4o-mini
    python3 scripts/preflight_real_run.py --provider gemini --model gemini-2.5-flash
    python3 scripts/preflight_real_run.py --dry-run          # checks 1-2 only, no LLM call
    python3 scripts/preflight_real_run.py --tool-calling text   # test the TOOL_CALL protocol

1. Is Ollama reachable, and which models are pulled?
2. Are OPENAI_API_KEY / GEMINI_API_KEY set? (Values are never printed.)
3. A live one-hop tool-calling test: a SwarmAgent with one probe tool is asked
   to call it. It passes only if the model's reply is parsed into a tool call,
   the tool runs, and its ``tool.call`` span lands in a scratch SQLite database.
   ``--tool-calling`` (default ``auto``, as in real runs: native function
   calling where the provider supports it) picks the calling protocol.

With ``--provider auto`` the first ready provider is used (Ollama, then OpenAI,
then Gemini) and the live test is skipped, with exit code 0, when none is
ready. Naming a provider that is not ready is a failure.

Exit codes: 0 passed, skipped or dry run; 1 the live test failed or the named
provider is not ready; 2 usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

try:
    import agent_bench  # noqa: F401
except ModuleNotFoundError:  # running from a checkout without `pip install -e .`
    sys.path.insert(0, str(ROOT / "src"))

from agent_bench.agent import SwarmAgent, describe_tools, resolve_tool_calling  # noqa: E402
from agent_bench.analytics.cost_model import UnknownModelError, estimate_run_cost  # noqa: E402
from agent_bench.config import (  # noqa: E402
    DEFAULT_OLLAMA_URL,
    AgentExecutionParams,
    AgentProfile,
)
from agent_bench.env import load_env_file  # noqa: E402
from agent_bench.llm import (  # noqa: E402
    BaseLLMProvider,
    GeminiLLMProvider,
    LLMProviderError,
    OllamaLLMProvider,
    OpenAICompatibleProvider,
    list_gemini_models,
)
from agent_bench.runner.resilient_batch import check_ollama  # noqa: E402
from agent_bench.telemetry import init_telemetry  # noqa: E402

DEFAULT_MODELS = {"openai": "gpt-4o-mini", "gemini": "gemini-2.5-flash"}
PREFERRED_OLLAMA_MODELS = ("llama3.1:8b", "qwen3:8b", "llama3:8b", "qwen2.5:7b", "llama3.2:3b")
KEY_ENVS = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
PROBE_ORDER_ID = "A-1001"
PROBE_STATUS = "SHIPPED-7F3A"
PROBE_TOOL = "lookup_order_status"
TASK = (
    f"Use the {PROBE_TOOL} tool to look up order {PROBE_ORDER_ID}. "
    "Respond with the tool call and nothing else."
)


def lookup_order_status(order_id: str) -> str:
    """Return the shipping status of an order."""
    return json.dumps({"order_id": order_id, "status": PROBE_STATUS})


def _mark(ok: bool | None) -> str:
    return {True: "PASS", False: "FAIL", None: "SKIP"}[ok]


def check_environment(ollama_url: str) -> dict[str, Any]:
    print("1. Ollama")
    status = check_ollama("probe", ollama_url, timeout=3.0)
    if status.reachable:
        models = ", ".join(status.available_models) or "none pulled (run `ollama pull <model>`)"
        print(f"   [PASS] reachable at {ollama_url}; models: {models}")
    else:
        print(f"   [SKIP] not reachable at {ollama_url} (start it with `ollama serve`)")
    print("2. Cloud API keys")
    keys = {}
    for provider, env in KEY_ENVS.items():
        keys[provider] = bool(os.environ.get(env))
        state = "set" if keys[provider] else "not set"
        print(f"   [{_mark(True if keys[provider] else None)}] {env} {state}")
    if keys["gemini"]:
        check_gemini_models(os.environ["GEMINI_API_KEY"])
    return {"ollama": status, "keys": keys}


def check_gemini_models(api_key: str) -> None:
    """List the Gemini models the key can call, so you know what to put in a profile."""
    try:
        models = asyncio.run(list_gemini_models(api_key))
    except LLMProviderError as exc:
        print(f"   [FAIL] {exc}")
        print(
            "          An AI Studio key lists models here. If yours is a Vertex AI "
            "credential, the Gemini provider needs its Vertex endpoint instead."
        )
        return
    more = f", ... (+{len(models) - 12} more)" if len(models) > 12 else ""
    shown = ", ".join(models[:12]) + more
    print(f"   [PASS] Gemini key can call {len(models)} model(s): {shown or 'none'}")


def choose_target(
    provider: str, model: str | None, env: dict[str, Any]
) -> tuple[str | None, str | None, str]:
    """(provider, model, reason); provider is None when nothing is ready."""
    ollama = env["ollama"]
    pulled = ollama.available_models if ollama.reachable else []

    def ollama_model() -> str | None:
        if model:
            wanted = model if ":" in model else f"{model}:latest"
            return model if wanted in pulled else None
        preferred = [m for m in PREFERRED_OLLAMA_MODELS if m in pulled]
        return (preferred or pulled or [None])[0]

    candidates = ("ollama", "openai", "gemini") if provider == "auto" else (provider,)
    reasons = []
    for name in candidates:
        if name == "ollama":
            chosen = ollama_model()
            if chosen:
                return name, chosen, "ready"
            if not ollama.reachable:
                reasons.append("ollama: not reachable")
            else:
                missing = f"model '{model}' is not pulled" if model else "no models pulled"
                reasons.append(f"ollama: {missing}")
        elif env["keys"][name]:
            return name, model or DEFAULT_MODELS[name], "ready"
        else:
            reasons.append(f"{name}: ${KEY_ENVS[name]} not set")
    return None, None, "; ".join(reasons)


def build_provider(provider: str, model: str, args: argparse.Namespace) -> BaseLLMProvider:
    if provider == "ollama":
        return OllamaLLMProvider(model, base_url=args.ollama_url, timeout=args.timeout)
    if provider == "openai":
        return OpenAICompatibleProvider(model, base_url=args.base_url, timeout=args.timeout)
    return GeminiLLMProvider(model, timeout=args.timeout)


async def live_tool_test(provider_name: str, model: str, args: argparse.Namespace) -> bool:
    tools = {PROBE_TOOL: lookup_order_status}
    profile = AgentProfile(
        agent_id="PREFLIGHT-AGENT",
        role_persona="You are a precise operations assistant that uses tools when asked.",
        execution_parameters=AgentExecutionParams(temperature=0.0, max_output_tokens=256),
        assigned_tools=[PROBE_TOOL],
    )
    with tempfile.TemporaryDirectory(prefix="agent_bench_preflight_") as scratch:
        db = Path(scratch) / "preflight.db"
        tracer_provider = init_telemetry(db)
        try:
            async with build_provider(provider_name, model, args) as llm:
                mode = getattr(args, "tool_calling", "auto")
                native = resolve_tool_calling(mode, llm)
                print(f"   tool calling: {'native' if native else 'text'} ({mode})")
                agent = SwarmAgent(
                    profile,
                    llm,
                    system_prompt=f"{profile.role_persona}\n\n"
                    + describe_tools(tools, native=native),
                    tools=tools,
                    tracer=tracer_provider.get_tracer("agent_bench"),
                    tool_calling="native" if native else "text",
                )
                reply = await agent.act(TASK, run_id="preflight")
        except LLMProviderError as exc:
            print(f"   [FAIL] {provider_name} call failed: {exc}")
            return False
        finally:
            tracer_provider.shutdown()
        with closing(sqlite3.connect(db)) as conn:
            spans = conn.execute(
                "SELECT attributes_json FROM spans WHERE name = 'tool.call'"
            ).fetchall()

    print(
        f"   reply in {reply.latency_ms:,.0f} ms, {reply.prompt_tokens} prompt + "
        f"{reply.completion_tokens} completion tokens ({reply.model})"
    )
    if reply.content.strip():
        print(f"   model output: {reply.content.strip().splitlines()[0][:160]}")
    calls = [c for c in reply.tool_calls if c.tool == PROBE_TOOL]
    ok_call = next((c for c in calls if c.ok and PROBE_STATUS in c.output), None)
    formats = sorted({json.loads(row[0]).get("call_format", "?") for row in spans})
    checks = [
        (bool(reply.tool_calls), "reply parsed into a tool call"),
        (ok_call is not None, f"{PROBE_TOOL} executed and returned the probe status"),
        (
            bool(spans),
            f"tool.call span persisted to SQLite ({len(spans)} span(s), "
            f"format: {', '.join(formats) or '-'})",
        ),
    ]
    for ok, label in checks:
        print(f"   [{_mark(ok)}] {label}")
    if ok_call is not None and ok_call.args.get("order_id") != PROBE_ORDER_ID:
        print(
            f"   [WARN] model passed order_id={ok_call.args.get('order_id')!r}, "
            f"expected {PROBE_ORDER_ID!r}"
        )
    try:
        cost = estimate_run_cost(reply.model, reply.prompt_tokens, reply.completion_tokens)
        print(
            f"   cost of this call: ${cost.estimated_usd:.6f} "
            f"(gpt-4o would be ${cost.frontier_baseline_usd:.6f})"
        )
    except UnknownModelError:
        print(f"   cost: no price for '{reply.model}' in MODEL_PRICING_PER_1M_TOKENS")
    return all(ok for ok, _ in checks)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check providers and run a live tool-calling test before a real sweep."
    )
    parser.add_argument(
        "--provider", choices=("auto", "ollama", "openai", "gemini"), default="auto"
    )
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
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds per LLM call")
    parser.add_argument(
        "--tool-calling",
        choices=("auto", "native", "text"),
        default="auto",
        help="native function calling, the TOOL_CALL text protocol, or auto (native if supported)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="run checks 1-2 only; never call an LLM"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_file(ROOT / ".env")  # before parsing: --ollama-url defaults read the environment
    args = build_parser().parse_args(argv)
    if args.ollama_url and "://" not in args.ollama_url:  # OLLAMA_HOST is often host:port
        args.ollama_url = f"http://{args.ollama_url}"
    env = check_environment(args.ollama_url)
    provider, model, reason = choose_target(args.provider, args.model, env)

    print("3. Live tool-calling test")
    if provider is None:
        print(f"   [SKIP] no provider ready ({reason})")
        if args.provider != "auto" and not args.dry_run:
            print(f"Preflight FAILED: --provider {args.provider} is not ready.")
            return 1
        print("Preflight finished: live test skipped.")
        return 0
    if args.dry_run:
        print(f"   [SKIP] dry run: would test {provider} / {model}")
        print("Preflight dry run finished.")
        return 0
    print(f"   testing {provider} / {model} ...", flush=True)
    passed = asyncio.run(live_tool_test(provider, model, args))
    if passed:
        print(f"Preflight PASSED: {provider} / {model} can call tools end to end.")
        return 0
    print(f"Preflight FAILED: fix the issues above before sweeping with {provider} / {model}.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
