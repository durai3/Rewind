# agent-bench

Multi-agent benchmarking framework that measures how network interaction topologies
(star, mesh, tree, chain, blackboard, debate) affect latency, token cost, and accuracy.

## Sprint 1 scope

- `agent_bench.config` – Pydantic v2 schemas + `load_config()` for JSON run profiles
- `agent_bench.skills` – Markdown skill packs injected into agent system prompts
- `agent_bench.llm` – `MockLLMProvider` (offline, deterministic) and `OllamaLLMProvider`
- `agent_bench.agent` – `SwarmAgent` (every `act()` is an `agent.act` span) and `AgentFactory`
- `agent_bench.telemetry` – OpenTelemetry exporter writing spans to SQLite

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
```

Query telemetry:

```sql
SELECT json_extract(attributes_json, '$.agent_id')        AS agent,
       SUM(json_extract(attributes_json, '$.prompt_tokens')) AS prompt_tokens,
       AVG(duration_ms)                                     AS avg_ms
FROM spans WHERE name = 'agent.act' GROUP BY agent;
```
