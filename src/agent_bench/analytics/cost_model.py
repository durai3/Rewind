"""USD cost estimates for benchmark runs, priced per model against a frontier baseline.

    estimate_run_cost("llama3.1:8b", prompt_tokens=12_000, completion_tokens=3_000)
    summarize_db_costs("logs/telemetry_metrics.db")

Cloud prices are public list prices (standard tier, USD per 1M tokens) at the
time of writing; providers change them, so check ``MODEL_PRICING_PER_1M_TOKENS``
against the providers' pricing pages before publishing results. Gemini 2.5 Pro
is priced at its <=200k-token prompt tier.

Local models have no invoice, so they are priced at amortized compute: the
machine's hourly cost (hardware written off over its life, plus electricity)
divided by measured prefill and decode throughput. The defaults below describe
a ~$2,000 consumer-GPU workstation running 24/7 for 3 years (~$0.076/h) drawing
~300 W at $0.15/kWh (~$0.045/h); pass your own numbers to ``local_pricing``.

Model names are matched case-insensitively after dropping any ``provider/``
prefix and Ollama's ``:latest`` tag (an untagged ``llama3`` is ``llama3:8b``,
as in Ollama), first exactly, then by the longest priced
name followed by ``-``, ``:`` or ``@`` (so ``gpt-4o-2024-08-06`` is ``gpt-4o``
and ``llama3.1:8b-instruct-q4_K_M`` is ``llama3.1:8b``).

Any other Ollama-style ``name:tag`` falls back to amortized local compute,
scaled by the parameter count in the name (``70b``, ``1.5b``, ``8x7b``; none
means the 7-8B class), with ``pricing_source="local_fallback"``: throughput is
taken as inversely proportional to size, so ``llama3.1:70b`` costs 70/8 of an
8B model rather than passing as one. Cloud names that also contain ``:``
(Bedrock's ``anthropic.claude-...-v1:0``, OpenRouter's ``...:free``) never fall
back, so an unlisted cloud model is reported as unpriced, not priced as local
hardware.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

FRONTIER_MODEL = "gpt-4o"

LOCAL_HOURLY_USD = 0.12
LOCAL_8B_THROUGHPUT = (1_000.0, 40.0)  # (prefill, decode) tokens/s for 7-8B models
LOCAL_3B_THROUGHPUT = (2_000.0, 80.0)


def local_pricing(
    prefill_tokens_per_s: float,
    decode_tokens_per_s: float,
    hourly_usd: float = LOCAL_HOURLY_USD,
) -> tuple[float, float]:
    """Amortized ``(input_usd, output_usd)`` per 1M tokens for a self-hosted model."""
    if prefill_tokens_per_s <= 0 or decode_tokens_per_s <= 0 or hourly_usd < 0:
        raise ValueError("throughput must be > 0 and hourly_usd >= 0")
    per_token_second = hourly_usd / 3600 * 1_000_000
    return per_token_second / prefill_tokens_per_s, per_token_second / decode_tokens_per_s


def local_pricing_for_size(params_billions: float) -> tuple[float, float]:
    """Amortized local pricing for a model of the given size, scaling the 7-8B
    throughput inversely with parameter count (floored at 1B)."""
    scale = 8.0 / max(params_billions, 1.0)
    prefill, decode = LOCAL_8B_THROUGHPUT
    return local_pricing(prefill * scale, decode * scale)


_LOCAL_8B = local_pricing(*LOCAL_8B_THROUGHPUT)
_LOCAL_4B = local_pricing_for_size(4)
_LOCAL_3B = local_pricing(*LOCAL_3B_THROUGHPUT)

# (input_usd, output_usd) per 1M tokens.
MODEL_PRICING_PER_1M_TOKENS: dict[str, tuple[float, float]] = {
    # OpenAI
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    # Google
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    # Anthropic
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-5-haiku": (0.80, 4.00),
    # Local (amortized compute, see module docstring)
    "llama3:8b": _LOCAL_8B,
    "llama3.1:8b": _LOCAL_8B,
    "qwen2.5:7b": _LOCAL_8B,
    "qwen3:8b": _LOCAL_8B,
    "mistral:7b": _LOCAL_8B,
    "llama2:7b": _LOCAL_8B,
    "gemma3:4b": _LOCAL_4B,
    "llama3.2:3b": _LOCAL_3B,
    # Offline mock runs cost nothing
    "mock": (0.0, 0.0),
}

# Ollama's untagged names, matched exactly: a prefix match would price
# llama3.1:70b as the 8B model.
_ALIASES = {
    "llama3": "llama3:8b",
    "llama3.1": "llama3.1:8b",
    "llama3.2": "llama3.2:3b",
    "qwen2.5": "qwen2.5:7b",
    "qwen3": "qwen3:8b",
    "mistral": "mistral:7b",
    "llama2": "llama2:7b",
    "gemma3": "gemma3:4b",
}
_BOUNDARIES = ("-", ":", "@")

LOCAL_FALLBACK_PREFIX = "local:"
_OLLAMA_TAG = re.compile(r"^[a-z0-9][a-z0-9._-]*:[a-z0-9._-]+$")
_CLOUD_VENDOR_PREFIX = re.compile(r"^[a-z]+\.")  # anthropic.claude-..., meta.llama3-...
_CLOUD_FAMILIES = ("gpt-", "chatgpt", "o1-", "o3-", "o4-", "claude", "gemini")
_ROUTER_VARIANTS = {"free", "beta", "extended", "nitro", "floor", "online", "thinking"}
_MOE_SIZE = re.compile(r"(?<![a-z0-9.])(\d+)x(\d+(?:\.\d+)?)b(?![a-z0-9])")
_PARAM_SIZE = re.compile(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)([bm])(?![a-z0-9])")

PricingSource = Literal["listed", "local_fallback"]


class UnknownModelError(KeyError):
    """No price is known for a model name."""


class CostEstimate(BaseModel):
    model: str
    pricing_key: str
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    pricing_source: PricingSource = "listed"
    input_usd_per_1m: float
    output_usd_per_1m: float
    estimated_usd: float
    frontier_model: str
    frontier_baseline_usd: float
    savings_vs_frontier_pct: float | None = Field(
        description="100 * (baseline - estimate) / baseline; None when the baseline is 0"
    )


def resolve_pricing(model: str) -> tuple[str, tuple[float, float], PricingSource]:
    """``(pricing_key, (input_usd, output_usd) per 1M, source)`` for ``model``.

    Listed models first; then the local-compute fallback for Ollama tags, whose
    key is ``local:<size>b`` (``local:default`` when the tag names no size).
    Raises UnknownModelError when neither applies.
    """
    raw = model.strip().lower().rsplit("/", 1)[-1]
    name = _ALIASES.get(raw.removesuffix(":latest"), raw.removesuffix(":latest"))
    if name in MODEL_PRICING_PER_1M_TOKENS:
        return name, MODEL_PRICING_PER_1M_TOKENS[name], "listed"
    matches = [
        key
        for key in MODEL_PRICING_PER_1M_TOKENS
        if name.startswith(key) and name[len(key)] in _BOUNDARIES
    ]
    if matches:
        key = max(matches, key=len)
        return key, MODEL_PRICING_PER_1M_TOKENS[key], "listed"
    if _is_ollama_tag(raw):
        size = _param_billions(raw)
        key = LOCAL_FALLBACK_PREFIX + (f"{size:g}b" if size is not None else "default")
        return key, local_pricing_for_size(size if size is not None else 8.0), "local_fallback"
    raise UnknownModelError(
        f"no price for model '{model}'; add it to MODEL_PRICING_PER_1M_TOKENS"
    )


def resolve_pricing_key(model: str) -> str:
    """The pricing key for ``model`` (see ``resolve_pricing``); UnknownModelError if none."""
    return resolve_pricing(model)[0]


def _is_ollama_tag(name: str) -> bool:
    if not _OLLAMA_TAG.match(name) or _CLOUD_VENDOR_PREFIX.match(name):
        return False
    base, _, tag = name.partition(":")
    return not base.startswith(_CLOUD_FAMILIES) and tag not in _ROUTER_VARIANTS


def _param_billions(name: str) -> float | None:
    """Parameter count named in an Ollama tag (``70b``, ``1.5b``, ``135m``, ``8x7b``)."""
    if moe := _MOE_SIZE.search(name):
        return int(moe.group(1)) * float(moe.group(2))
    if size := _PARAM_SIZE.search(name):
        value = float(size.group(1))
        return value if size.group(2) == "b" else value / 1000
    return None


def _usd(prices: tuple[float, float], prompt_tokens: int, completion_tokens: int) -> float:
    input_price, output_price = prices
    return (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000


def _savings_pct(estimate: float, baseline: float) -> float | None:
    return None if baseline == 0 else (baseline - estimate) / baseline * 100


def estimate_run_cost(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    frontier_model: str = FRONTIER_MODEL,
) -> CostEstimate:
    """USD cost of the given token usage on ``model``, and on ``frontier_model`` for comparison."""
    if prompt_tokens < 0 or completion_tokens < 0:
        raise ValueError("token counts must be >= 0")
    key, prices, source = resolve_pricing(model)
    frontier_key, frontier_prices, _ = resolve_pricing(frontier_model)
    estimated = _usd(prices, prompt_tokens, completion_tokens)
    baseline = _usd(frontier_prices, prompt_tokens, completion_tokens)
    input_price, output_price = prices
    return CostEstimate(
        model=model,
        pricing_key=key,
        pricing_source=source,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        input_usd_per_1m=input_price,
        output_usd_per_1m=output_price,
        estimated_usd=estimated,
        frontier_model=frontier_key,
        frontier_baseline_usd=baseline,
        savings_vs_frontier_pct=_savings_pct(estimated, baseline),
    )


def summarize_db_costs(
    db_path: str | Path,
    *,
    sweep_id: str | None = None,
    frontier_model: str = FRONTIER_MODEL,
) -> list[dict[str, Any]]:
    """Total and mean USD spend per ``(domain, topology, routing_mode)``.

    Each run is priced from its ``agent.act`` spans, per the model that actually
    answered (so fallback-model calls are priced as such); runs without spans
    fall back to the ``benchmark_runs`` token totals and ``model`` column.
    Failed runs count too, since their tokens were spent. A run using any model
    without a price is reported in ``unpriced_runs`` and left out of the totals.
    """
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"No telemetry database at {path}")
    frontier_key, frontier_prices, _ = resolve_pricing(frontier_model)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "benchmark_runs" not in tables:
            return []
        sql = (
            "SELECT run_id, domain, topology, routing_mode, model, total_prompt_tokens, "
            "total_completion_tokens FROM benchmark_runs"
        )
        params: tuple[str, ...] = ()
        if sweep_id:
            sql += " WHERE sweep_id = ?"
            params = (sweep_id,)
        runs = conn.execute(sql, params).fetchall()
        usage: dict[str, list[tuple[str | None, int, int]]] = defaultdict(list)
        if "spans" in tables:
            for run_id, model, prompt, completion in conn.execute(
                "SELECT json_extract(attributes_json, '$.run_id'), "
                "json_extract(attributes_json, '$.model'), "
                "SUM(COALESCE(json_extract(attributes_json, '$.prompt_tokens'), 0)), "
                "SUM(COALESCE(json_extract(attributes_json, '$.completion_tokens'), 0)) "
                "FROM spans WHERE name = 'agent.act' GROUP BY 1, 2"
            ):
                usage[run_id].append((model, int(prompt or 0), int(completion or 0)))

    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for run_id, domain, topology, routing_mode, model, prompt, completion in runs:
        group = groups.setdefault(
            (domain, topology, routing_mode),
            {
                "domain": domain,
                "topology": topology,
                "routing_mode": routing_mode,
                "runs": 0,
                "priced_runs": 0,
                "unpriced_runs": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_usd": 0.0,
                "frontier_total_usd": 0.0,
                "models": set(),
            },
        )
        group["runs"] += 1
        parts = usage.get(run_id) or [(model, int(prompt or 0), int(completion or 0))]
        try:
            prices = [resolve_pricing(str(m))[1] if m else None for m, _, _ in parts]
        except UnknownModelError:
            prices = [None]
        group["models"].update(str(m) for m, _, _ in parts if m)
        if None in prices:
            group["unpriced_runs"] += 1
            continue
        group["priced_runs"] += 1
        for price, (_, p, c) in zip(prices, parts):
            group["prompt_tokens"] += p
            group["completion_tokens"] += c
            group["total_usd"] += _usd(price, p, c)  # type: ignore[arg-type]
            group["frontier_total_usd"] += _usd(frontier_prices, p, c)

    summary = []
    for group in groups.values():
        priced = group["priced_runs"]
        group["avg_usd_per_run"] = group["total_usd"] / priced if priced else None
        group["savings_vs_frontier_pct"] = _savings_pct(
            group["total_usd"], group["frontier_total_usd"]
        )
        group["frontier_model"] = frontier_key
        group["models"] = sorted(group["models"])
        summary.append(group)
    return sorted(summary, key=lambda g: (g["domain"], g["topology"], g["routing_mode"]))


__all__ = [
    "FRONTIER_MODEL",
    "MODEL_PRICING_PER_1M_TOKENS",
    "CostEstimate",
    "UnknownModelError",
    "estimate_run_cost",
    "local_pricing",
    "local_pricing_for_size",
    "resolve_pricing",
    "resolve_pricing_key",
    "summarize_db_costs",
]
