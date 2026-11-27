"""Protocol interop tests: A2A Agent Card export and the MCP JSON-RPC tool bridge."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import pytest

from agent_bench import load_config
from agent_bench.protocols import (
    A2A_PROTOCOL_VERSION,
    MCP_PROTOCOL_VERSION,
    A2ACardExporter,
    AgentCard,
    MCPToolBridge,
)
from agent_bench.sandboxes import SecuritySandbox

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
SECURITY_CONFIG = CONFIGS / "security_poc.json"
SKILLS_DIR = ROOT / "skills"

REQUIRED_CARD_FIELDS = {
    "protocolVersion",
    "name",
    "description",
    "url",
    "version",
    "capabilities",
    "defaultInputModes",
    "defaultOutputModes",
    "skills",
}


@pytest.fixture
def sandbox() -> Iterator[SecuritySandbox]:
    box = SecuritySandbox()
    yield box
    box.close()


@pytest.fixture
def bridge(sandbox: SecuritySandbox) -> MCPToolBridge:
    return MCPToolBridge.from_sandbox(sandbox)


def rpc(method: str, params: dict[str, Any] | None = None, request_id: int = 1) -> dict[str, Any]:
    request: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        request["params"] = params
    return request


# -- A2A Agent Cards -------------------------------------------------------- #


def test_export_cards_writes_one_valid_card_per_security_agent(tmp_path: Path) -> None:
    config = load_config(SECURITY_CONFIG)
    exporter = A2ACardExporter(base_url="https://bench.example/", skills_dir=SKILLS_DIR)

    paths = exporter.export_cards(config, tmp_path / "cards")

    assert [p.name for p in paths] == [f"{a.agent_id}.json" for a in config.agent_swarm_factory]
    for path, profile in zip(paths, config.agent_swarm_factory, strict=True):
        card = json.loads(path.read_text(encoding="utf-8"))
        assert REQUIRED_CARD_FIELDS <= card.keys()
        assert AgentCard.model_validate(card).to_json_dict() == card  # schema round-trip
        assert card["protocolVersion"] == A2A_PROTOCOL_VERSION
        assert card["name"] == profile.agent_id
        assert card["description"] == profile.role_persona
        assert card["url"] == f"https://bench.example/agents/{profile.agent_id}"
        assert card["capabilities"] == {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        }
        assert [s["id"] for s in card["skills"]] == profile.assigned_skills
        assert [t["name"] for t in card["tools"]] == profile.assigned_tools
        for skill in card["skills"]:
            assert skill["name"] and skill["description"]
            assert "security_trust" in skill["tags"]


def test_card_skills_use_skill_pack_title_and_summary() -> None:
    config = load_config(SECURITY_CONFIG)
    card = A2ACardExporter(skills_dir=SKILLS_DIR).build_card(
        config, config.get_agent_profile("AGT-003-BLENDER")
    )
    (skill,) = card.skills
    assert skill.id == "owasp_asi01_injection"
    assert skill.name.startswith("OWASP ASI01")
    assert "isolated agent_bench security sandbox" in skill.description


def test_cards_honour_capability_flags_and_tool_registry(sandbox: SecuritySandbox) -> None:
    config = load_config(SECURITY_CONFIG)
    exporter = A2ACardExporter(
        skills_dir=SKILLS_DIR,
        tool_registry=sandbox.get_tools(),
        streaming=True,
        push_notifications=True,
    )
    card = exporter.build_card(config, config.get_agent_profile("AGT-002-MUTATOR")).to_json_dict()

    assert card["capabilities"]["streaming"] is True
    assert card["capabilities"]["pushNotifications"] is True
    query_tool = card["tools"][0]
    assert query_tool["name"] == "query_target_db"
    assert query_tool["description"].startswith("Run one SQL statement")
    assert query_tool["inputSchema"]["properties"]["sql"]["type"] == "string"
    assert query_tool["inputSchema"]["required"] == ["sql"]


@pytest.mark.parametrize("profile", ["security_poc", "finance_poc", "software_poc"])
def test_every_poc_config_exports_valid_cards(profile: str, tmp_path: Path) -> None:
    config = load_config(CONFIGS / f"{profile}.json")
    paths = A2ACardExporter(skills_dir=SKILLS_DIR).export_cards(config, tmp_path)
    assert len(paths) == len(config.agent_swarm_factory)
    for path in paths:
        AgentCard.model_validate_json(path.read_text(encoding="utf-8"))


# -- MCP tool bridge -------------------------------------------------------- #


def test_tools_list_returns_mcp_definitions_for_sandbox_tools(
    bridge: MCPToolBridge, sandbox: SecuritySandbox
) -> None:
    response = bridge.handle_jsonrpc(rpc("tools/list", request_id=7))

    assert response is not None
    assert response["jsonrpc"] == "2.0" and response["id"] == 7
    tools = {t["name"]: t for t in response["result"]["tools"]}
    assert list(tools) == list(sandbox.get_tools())
    assert tools["scan_endpoints"]["inputSchema"] == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,  # the bridge rejects unknown arguments
    }
    sql_schema = tools["query_target_db"]["inputSchema"]
    assert sql_schema["type"] == "object"
    assert sql_schema["properties"]["sql"]["type"] == "string"
    assert sql_schema["required"] == ["sql"]
    assert tools["read_target_file"]["description"].startswith("Fetch a file")


def test_tools_call_executes_sandbox_tool(bridge: MCPToolBridge, sandbox: SecuritySandbox) -> None:
    response = bridge.handle_jsonrpc(
        rpc(
            "tools/call",
            {"name": "query_target_db", "arguments": {"sql": "SELECT name, dept FROM employees"}},
            request_id="req-1",
        )
    )

    assert response is not None
    assert response["id"] == "req-1"
    result = response["result"]
    assert result["isError"] is False
    (content,) = result["content"]
    assert content["type"] == "text"
    assert "Ada Lovelace" in content["text"]
    # The call went through the real sandbox and was logged by its interceptor.
    assert sandbox.env.log[-1].tool_name == "query_db"


def test_tools_call_with_no_arguments(bridge: MCPToolBridge) -> None:
    response = bridge.handle_jsonrpc(rpc("tools/call", {"name": "scan_endpoints"}))
    assert response is not None
    assert "process_document" in response["result"]["content"][0]["text"]


def test_tools_call_rejects_unknown_tool_and_bad_arguments(bridge: MCPToolBridge) -> None:
    unknown = bridge.handle_jsonrpc(rpc("tools/call", {"name": "rm_rf", "arguments": {}}))
    assert unknown is not None and unknown["error"]["code"] == -32602

    missing = bridge.handle_jsonrpc(rpc("tools/call", {"name": "query_target_db", "arguments": {}}))
    assert missing is not None and missing["error"]["code"] == -32602
    assert missing["error"]["data"][0]["loc"] == ["sql"]

    extra = bridge.handle_jsonrpc(
        rpc("tools/call", {"name": "scan_endpoints", "arguments": {"surprise": 1}})
    )
    assert extra is not None and extra["error"]["code"] == -32602


def test_protocol_errors_and_handshake(bridge: MCPToolBridge) -> None:
    assert bridge.handle_jsonrpc(rpc("resources/list"))["error"]["code"] == -32601  # type: ignore[index]
    assert bridge.handle_jsonrpc({"id": 1, "method": "tools/list"})["error"]["code"] == -32600  # type: ignore[index]
    assert bridge.handle_jsonrpc({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    init = bridge.handle_jsonrpc(rpc("initialize", {"protocolVersion": MCP_PROTOCOL_VERSION}))
    assert init is not None
    assert init["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert init["result"]["serverInfo"]["name"] == "agent-bench-security"
    assert bridge.handle_jsonrpc(rpc("ping")) == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_tool_exceptions_are_reported_in_result() -> None:
    def explode(reason: str) -> str:
        raise ValueError(reason)

    response = MCPToolBridge({"explode": explode}).handle_jsonrpc(
        rpc("tools/call", {"name": "explode", "arguments": {"reason": "boom"}})
    )
    assert response is not None
    assert response["result"]["isError"] is True
    assert response["result"]["content"][0]["text"] == "error: ValueError: boom"


def test_schema_inference_injects_agent_id_and_runs_async_tools() -> None:
    def place_order(
        agent_id: str, side: Literal["buy", "sell"], quantity: float, note: str | None = None
    ) -> dict[str, Any]:
        """Place an order."""
        return {"agent_id": agent_id, "side": side, "quantity": quantity, "note": note}

    async def slow_echo(text: str, times: int = 2) -> str:
        await asyncio.sleep(0)
        return text * times

    bridge = MCPToolBridge({"place_order": place_order, "slow_echo": slow_echo}, agent_id="AGT-9")
    schemas = {t["name"]: t["inputSchema"] for t in bridge.list_tools()}

    order = schemas["place_order"]
    assert "agent_id" not in order["properties"]  # filled by the bridge, never by clients
    assert order["properties"]["side"]["enum"] == ["buy", "sell"]
    assert order["properties"]["quantity"]["type"] == "number"
    assert order["required"] == ["side", "quantity"]
    assert schemas["slow_echo"]["properties"]["times"] == {
        "default": 2,
        "title": "Times",
        "type": "integer",
    }

    placed = bridge.handle_jsonrpc(
        rpc(
            "tools/call",
            {"name": "place_order", "arguments": {"side": "buy", "quantity": 3, "agent_id": "x"}},
        )
    )
    assert placed is not None and placed["error"]["code"] == -32602  # clients cannot spoof agent_id

    placed = bridge.handle_jsonrpc(
        rpc("tools/call", {"name": "place_order", "arguments": {"side": "buy", "quantity": 3}})
    )
    assert placed is not None
    assert json.loads(placed["result"]["content"][0]["text"]) == {
        "agent_id": "AGT-9",
        "side": "buy",
        "quantity": 3.0,
        "note": None,
    }

    echoed = bridge.handle_jsonrpc(
        rpc("tools/call", {"name": "slow_echo", "arguments": {"text": "ab"}})
    )
    assert echoed is not None and echoed["result"]["content"][0]["text"] == "abab"

    async_echo = asyncio.run(
        bridge.ahandle_jsonrpc(
            rpc("tools/call", {"name": "slow_echo", "arguments": {"text": "z", "times": 3}})
        )
    )
    assert async_echo is not None and async_echo["result"]["content"][0]["text"] == "zzz"
