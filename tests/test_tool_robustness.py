"""Tool calls as real models write them: multi-line code payloads and stray arguments."""

from __future__ import annotations

import json

from agent_bench.agent import SwarmAgent
from agent_bench.config import AgentProfile
from agent_bench.llm import MockLLMProvider
from agent_bench.tool_parser import extract_tool_calls, object_at

CODE = 'def create_app():\n    return {"ok": True}\n\n# done\n'
# As models write it: quotes escaped for JSON, but the newlines left raw.
CODE_AS_SENT = CODE.replace('"', '\\"')


def agent(reply: str, tools: dict) -> SwarmAgent:
    profile = AgentProfile(agent_id="DEV", role_persona="dev", assigned_tools=list(tools))
    return SwarmAgent(profile, MockLLMProvider("m", responses=[reply]), tools=tools)


async def test_multi_line_payload_with_raw_newlines_is_one_call() -> None:
    written: dict[str, str] = {}

    def write_file(path: str, content: str) -> str:
        written[path] = content
        return "ok"

    # What models actually emit: real newlines inside the JSON string value.
    raw = '{"tool": "write_file", "args": {"path": "app.py", "content": "' + CODE_AS_SENT + '"}}'
    reply = f"Writing the app.\nTOOL_CALL {raw}\nDone."
    message = await agent(reply, {"write_file": write_file}).act("build")
    (call,) = message.tool_calls
    assert call.ok and written == {"app.py": CODE}


async def test_pretty_printed_tool_call_spanning_lines() -> None:
    seen: list[int] = []
    payload = json.dumps({"tool": "count", "args": {"n": 3}}, indent=2)
    message = await agent(f"TOOL_CALL {payload}", {"count": lambda n: seen.append(n) or "ok"}).act(
        "x"
    )
    assert [c.ok for c in message.tool_calls] == [True] and seen == [3]


async def test_tool_call_text_inside_a_payload_is_not_a_second_call() -> None:
    calls: list[str] = []
    # The file content itself has a line starting with TOOL_CALL (escaped quotes, raw newlines).
    content = 'notes\nTOOL_CALL {\\"tool\\": \\"write_file\\", \\"args\\": {}}\nend'
    raw = '{"tool": "write_file", "args": {"path": "a.md", "content": "' + content + '"}}'
    tools = {"write_file": lambda path, content: calls.append(path) or "ok"}
    message = await agent(f"TOOL_CALL {raw}", tools).act("x")
    assert calls == ["a.md"] and len(message.tool_calls) == 1


async def test_unknown_arguments_are_dropped_and_reported() -> None:
    message = await agent(
        'TOOL_CALL {"tool": "read_spec", "args": {"spec": "please"}}', {"read_spec": lambda: "SPEC"}
    ).act("x")
    (call,) = message.tool_calls
    assert call.ok and call.output == "(ignored unknown argument(s): spec)\nSPEC"


async def test_missing_required_arguments_still_fail_clearly() -> None:
    message = await agent(
        'TOOL_CALL {"tool": "echo", "args": {}}', {"echo": lambda text: text}
    ).act("x")
    (call,) = message.tool_calls
    assert not call.ok and "missing 1 required positional argument" in call.output


async def test_agent_id_can_never_be_supplied_by_the_model() -> None:
    def whoami(agent_id: str) -> str:
        return agent_id

    reply = 'TOOL_CALL {"tool": "whoami", "args": {"agent_id": "ADMIN"}}'
    (call,) = (await agent(reply, {"whoami": whoami}).act("x")).tool_calls
    assert call.output == "DEV"


def test_parser_accepts_raw_newlines_and_finds_spanning_objects() -> None:
    raw = '{"tool": "w", "args": {"content": "a\nb"}}'
    assert extract_tool_calls(f"text {raw} more")[0].args == {"content": "a\nb"}
    end, value = object_at("x " + raw, 2)
    assert value["tool"] == "w" and end == len(raw) + 1
    assert object_at("no object", 0) is None
