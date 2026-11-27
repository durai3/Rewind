"""Serve sandbox tools over the Model Context Protocol (MCP) as JSON-RPC 2.0.

Pure Python + Pydantic, no MCP SDK: each tool's ``inputSchema`` is inferred
from its type annotations, and the same Pydantic model validates the
``arguments`` of every ``tools/call`` before the tool runs.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from agent_bench import __version__
from agent_bench.agent import AGENT_ID_PARAM, Tool
from agent_bench.sandboxes.base import BaseSandbox

JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2025-06-18"

INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

_VARIADIC = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


def _signature(tool: Tool) -> inspect.Signature | None:
    try:
        try:
            return inspect.signature(tool, eval_str=True)
        except NameError:  # an annotation that cannot be resolved at runtime
            return inspect.signature(tool)
    except (TypeError, ValueError):
        return None


def _arguments_model(name: str, sig: inspect.Signature | None) -> type[BaseModel]:
    """Pydantic model of a tool's MCP-visible parameters.

    ``agent_id`` is hidden from clients and filled by the bridge, mirroring
    SwarmAgent. Unannotated (or unresolvable) parameters accept any JSON value.
    """
    if sig is None:  # no introspectable signature: pass arguments through as-is
        return create_model(f"{name}_arguments", __config__=ConfigDict(extra="allow"))
    fields: dict[str, Any] = {}
    for param in sig.parameters.values():
        if param.name == AGENT_ID_PARAM or param.kind in _VARIADIC:
            continue
        annotation = param.annotation
        if annotation is inspect.Parameter.empty or isinstance(annotation, str):
            annotation = Any
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[param.name] = (annotation, default)
    return create_model(f"{name}_arguments", __config__=ConfigDict(extra="forbid"), **fields)


def _input_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    schema.setdefault("properties", {})
    return schema


def _to_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump_json()
    if isinstance(result, (dict, list, tuple)):
        return json.dumps(result, default=str)
    return str(result)


def _response(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": error}


def _tool_result(text: str, *, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _run_to_completion(awaitable: Awaitable[Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:

        async def _await() -> Any:
            return await awaitable

        return asyncio.run(_await())
    if inspect.iscoroutine(awaitable):
        awaitable.close()  # avoid a "never awaited" warning
    raise RuntimeError("async tool called inside a running event loop; use ahandle_jsonrpc")


@dataclass(frozen=True)
class _PendingCall:
    """A validated ``tools/call`` whose tool has not run yet."""

    request_id: Any
    invoke: Callable[[], Any]

    def succeeded(self, result: Any) -> dict[str, Any]:
        return _response(self.request_id, _tool_result(_to_text(result), is_error=False))

    def failed(self, exc: Exception) -> dict[str, Any]:
        # MCP reports tool failures inside the result so the model can see
        # them; JSON-RPC errors are reserved for protocol problems.
        text = f"error: {type(exc).__name__}: {exc}"
        return _response(self.request_id, _tool_result(text, is_error=True))


class MCPToolBridge:
    """Exposes a tool registry (e.g. ``BaseSandbox.get_tools()``) as an MCP server.

    Handles ``initialize``, ``ping``, ``tools/list`` and ``tools/call``.
    Requests without an ``id`` are notifications and get no response.
    """

    def __init__(
        self,
        tools: Mapping[str, Tool],
        *,
        agent_id: str = "mcp-client",
        server_name: str = "agent-bench",
        server_version: str = __version__,
    ) -> None:
        self.tools: dict[str, Tool] = dict(tools)
        self.agent_id = agent_id
        self.server_name = server_name
        self.server_version = server_version
        self._models: dict[str, type[BaseModel]] = {}
        self._takes_agent_id: dict[str, bool] = {}
        for name, tool in self.tools.items():
            sig = _signature(tool)
            self._models[name] = _arguments_model(name, sig)
            self._takes_agent_id[name] = sig is not None and AGENT_ID_PARAM in sig.parameters

    @classmethod
    def from_sandbox(cls, sandbox: BaseSandbox, **kwargs: Any) -> MCPToolBridge:
        kwargs.setdefault("server_name", f"agent-bench-{sandbox.domain}")
        return cls(sandbox.get_tools(), **kwargs)

    def list_tools(self) -> list[dict[str, Any]]:
        """MCP tool definitions, in registry order."""
        return [
            {
                "name": name,
                "description": inspect.getdoc(tool) or "",
                "inputSchema": _input_schema(self._models[name]),
            }
            for name, tool in self.tools.items()
        ]

    def handle_jsonrpc(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        """Answer one JSON-RPC 2.0 request; async tools are run to completion."""
        outcome = self._dispatch(request)
        if not isinstance(outcome, _PendingCall):
            return outcome
        try:
            result = outcome.invoke()
            if inspect.isawaitable(result):
                result = _run_to_completion(result)
        except Exception as exc:
            return outcome.failed(exc)
        return outcome.succeeded(result)

    async def ahandle_jsonrpc(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        """Async variant of ``handle_jsonrpc`` for use inside an event loop."""
        outcome = self._dispatch(request)
        if not isinstance(outcome, _PendingCall):
            return outcome
        try:
            result = outcome.invoke()
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            return outcome.failed(exc)
        return outcome.succeeded(result)

    # -- dispatch ------------------------------------------------------------ #

    def _dispatch(self, request: Any) -> dict[str, Any] | _PendingCall | None:
        if not isinstance(request, Mapping):
            return _error(None, INVALID_REQUEST, "Invalid Request: expected a JSON object")
        request_id = request.get("id")
        if request.get("jsonrpc") != JSONRPC_VERSION or not isinstance(request.get("method"), str):
            return _error(request_id, INVALID_REQUEST, "Invalid Request")
        if "id" not in request:
            return None
        params = request.get("params") or {}
        if not isinstance(params, Mapping):
            return _error(request_id, INVALID_PARAMS, "params must be an object")

        method = request["method"]
        if method == "initialize":
            return _response(request_id, self._initialize_result())
        if method == "ping":
            return _response(request_id, {})
        if method == "tools/list":
            return _response(request_id, {"tools": self.list_tools()})
        if method == "tools/call":
            return self._prepare_call(request_id, params)
        return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")

    def _initialize_result(self) -> dict[str, Any]:
        return {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.server_name, "version": self.server_version},
        }

    def _prepare_call(
        self, request_id: Any, params: Mapping[str, Any]
    ) -> dict[str, Any] | _PendingCall:
        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            return _error(request_id, INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, Mapping):
            return _error(request_id, INVALID_PARAMS, "arguments must be an object")
        try:
            validated = self._models[name].model_validate(dict(arguments))
        except ValidationError as exc:
            return _error(
                request_id,
                INVALID_PARAMS,
                f"Invalid arguments for tool '{name}'",
                data=json.loads(exc.json(include_url=False)),
            )
        kwargs = dict(validated)
        if self._takes_agent_id[name]:
            kwargs[AGENT_ID_PARAM] = self.agent_id
        tool = self.tools[name]
        return _PendingCall(request_id, lambda: tool(**kwargs))
