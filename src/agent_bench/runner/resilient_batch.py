"""Resilient batch runner for long local sweeps: Ollama pre-flight, resume, per-run timeouts.

Every finished run is committed to ``benchmark_runs`` immediately, so an
interrupted sweep (Ctrl-C, crash, reboot) loses at most the run in flight.
Re-running the same command with ``resume=True`` skips every
``(domain, topology, routing_mode, iteration)`` that already has a successful
row for the same provider and model; failed or timed-out runs are retried.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing
from typing import Any

import httpx
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from agent_bench.config import load_config
from agent_bench.runner.benchmark import BenchmarkRecord, BenchmarkRunner, RunSpec
from agent_bench.runner.scenarios import SCENARIOS

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_URL = "http://localhost:11434"
RunKey = tuple[str, str, str, int]


class OllamaStatus(BaseModel):
    base_url: str
    model: str
    reachable: bool
    model_available: bool
    available_models: list[str] = Field(default_factory=list)
    error: str | None = None

    @property
    def ready(self) -> bool:
        return self.reachable and self.model_available

    def explain(self) -> str:
        if not self.reachable:
            return (
                f"Ollama is not reachable at {self.base_url} ({self.error}). "
                "Start it with `ollama serve`."
            )
        if not self.model_available:
            available = ", ".join(self.available_models) or "none"
            return (
                f"Model '{self.model}' is not pulled (available: {available}). "
                f"Run `ollama pull {self.model}`."
            )
        return f"Ollama ready at {self.base_url} with '{self.model}'."


class OllamaUnavailableError(RuntimeError):
    def __init__(self, status: OllamaStatus) -> None:
        super().__init__(status.explain())
        self.status = status


def _with_tag(name: str) -> str:
    # Ollama reports untagged models as ":latest".
    return name if ":" in name else f"{name}:latest"


def check_ollama(
    model: str,
    base_url: str = DEFAULT_OLLAMA_URL,
    *,
    timeout: float = 5.0,
    transport: httpx.BaseTransport | None = None,
) -> OllamaStatus:
    """Query ``/api/tags``: is the server up, and is ``model`` pulled?"""
    status: dict[str, Any] = {"base_url": base_url, "model": model}
    try:
        with httpx.Client(base_url=base_url, timeout=timeout, transport=transport) as client:
            response = client.get("/api/tags")
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return OllamaStatus(**status, reachable=False, model_available=False, error=str(exc))
    names = sorted(
        {_with_tag(str(m.get("name") or m.get("model", ""))) for m in payload.get("models", [])}
    )
    return OllamaStatus(
        **status,
        reachable=True,
        model_available=_with_tag(model) in names,
        available_models=names,
    )


class ResilientBatchRunner(BenchmarkRunner):
    """BenchmarkRunner with pre-flight checks, checkpoint/resume, and run timeouts.

    Accepts every BenchmarkRunner argument, plus:
    ``resume`` – skip runs already completed successfully in ``db_path``;
    ``run_timeout_s`` – cancel a run that exceeds this and record it as failed;
    ``preflight`` – for ``provider="ollama"``, verify the server and model first;
    ``ollama_url`` / ``ollama_transport`` – where (and how) to check.
    """

    def __init__(
        self,
        *args: Any,
        resume: bool = True,
        run_timeout_s: float | None = 600.0,
        preflight: bool = True,
        ollama_url: str | None = None,
        ollama_transport: httpx.BaseTransport | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        if run_timeout_s is not None and run_timeout_s <= 0:
            raise ValueError("run_timeout_s must be positive")
        self.resume = resume
        self.run_timeout_s = run_timeout_s
        self.preflight = preflight
        self.ollama_url = ollama_url
        self.ollama_transport = ollama_transport
        self.skipped: list[RunSpec] = []
        self.ollama_status: OllamaStatus | None = None

    # -- planning ------------------------------------------------------------- #

    def model_for(self, domain: str) -> str:
        """The model a run in ``domain`` uses: the override, else the profile's."""
        if self.model:
            return self.model
        config = load_config(self.config_dir / SCENARIOS[domain].config_file)
        return config.base_compute_layer.primary_model

    def completed_keys(self) -> set[RunKey]:
        """Successful runs already in the database for this provider and model."""
        if not self.db_path.is_file():
            return set()
        with closing(sqlite3.connect(self.db_path)) as conn:
            listing = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            tables = {row[0] for row in listing}
            if "benchmark_runs" not in tables:
                return set()
            rows = conn.execute(
                "SELECT domain, topology, routing_mode, iteration, model FROM benchmark_runs "
                "WHERE status = 'ok' AND provider = ?",
                (self.provider,),
            ).fetchall()
        models = {d: self.model_for(d) for d in self.domains}
        return {
            (domain, topology, mode, int(iteration))
            for domain, topology, mode, iteration, model in rows
            if domain in models and model == models[domain]
        }

    def pending(self) -> list[RunSpec]:
        plan = self.plan()
        if not self.resume:
            self.skipped = []
            return plan
        done = self.completed_keys()
        self.skipped = [s for s in plan if _key(s) in done]
        return [s for s in plan if _key(s) not in done]

    # -- execution ------------------------------------------------------------ #

    def check_backend(self) -> OllamaStatus | None:
        """Raise OllamaUnavailableError unless every model needed is pulled."""
        if self.provider != "ollama":
            return None
        for domain in self.domains:
            url = self.ollama_url or load_config(
                self.config_dir / SCENARIOS[domain].config_file
            ).base_compute_layer.base_url
            status = check_ollama(self.model_for(domain), url, transport=self.ollama_transport)
            self.ollama_status = status
            if not status.ready:
                raise OllamaUnavailableError(status)
        return self.ollama_status

    async def run(self) -> list[BenchmarkRecord]:
        if self.preflight:
            self.check_backend()
        return await super().run()

    async def execute(self, spec: RunSpec, tracer_provider: TracerProvider) -> BenchmarkRecord:
        try:
            record = await asyncio.wait_for(
                self.run_one(spec, tracer_provider), timeout=self.run_timeout_s
            )
        except TimeoutError:
            record = self.error_record(
                spec,
                f"TimeoutError: run exceeded {self.run_timeout_s:g}s",
                model=self.model_for(spec.domain),
            )
        if record.status == "error":
            logger.warning(
                "run %s/%s/%s #%d failed: %s",
                spec.domain, spec.topology, spec.routing_mode, spec.iteration, record.error,
            )
        return record


def _key(spec: RunSpec) -> RunKey:
    return (spec.domain, spec.topology, spec.routing_mode, spec.iteration)
