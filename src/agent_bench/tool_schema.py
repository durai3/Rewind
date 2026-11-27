"""JSON Schemas for tool parameters, inferred from Python signatures.

One generator serves both places a tool is described to something outside
the process: the MCP bridge (``tools/list``) and native function calling
(``ToolSpec`` sent to an LLM provider). Keeping a single source means a tool
looks the same to an MCP client and to a model, and ``agent_id`` is hidden
from both.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, create_model

from agent_bench.llm import ToolSpec

Tool = Callable[..., Any]

# A tool parameter with this name is filled by the runtime with the calling
# agent's id, overriding anything the model sends, so agents cannot act as
# each other. It is hidden from every tool manifest and schema.
AGENT_ID_PARAM = "agent_id"

_VARIADIC = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


def tool_signature(tool: Tool) -> inspect.Signature | None:
    """The tool's signature with annotations resolved where possible; None if opaque."""
    try:
        try:
            return inspect.signature(tool, eval_str=True)
        except NameError:  # an annotation that cannot be resolved at runtime
            return inspect.signature(tool)
    except (TypeError, ValueError):
        return None


def arguments_model(name: str, sig: inspect.Signature | None) -> type[BaseModel]:
    """Pydantic model of a tool's caller-visible parameters.

    ``agent_id`` is excluded (the runtime fills it). Unannotated or
    unresolvable parameters accept any JSON value. Without an introspectable
    signature, any arguments pass through.
    """
    if sig is None:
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


def input_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON Schema as a tool ``inputSchema`` (always an object with properties)."""
    schema = model.model_json_schema()
    schema.pop("title", None)
    schema.setdefault("properties", {})
    return schema


def _without_titles(schema: Any) -> Any:
    """``schema`` minus Pydantic's auto-generated ``title`` keys.

    Titles repeat the property name, so for a model they are tokens that say
    nothing. A *property* called ``title`` is kept: keys of a ``properties``
    map are names, not schema keywords.
    """
    if isinstance(schema, list):
        return [_without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            out[key] = {name: _without_titles(sub) for name, sub in value.items()}
        else:
            out[key] = _without_titles(value)
    return out


def tool_spec(name: str, tool: Tool) -> ToolSpec:
    """The native function-calling declaration of one tool.

    Tools taking ``**kwargs`` accept arguments beyond their named parameters,
    so their schema does not forbid extra properties.
    """
    sig = tool_signature(tool)
    schema = input_schema(arguments_model(name, sig))
    if sig is not None and any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    ):
        schema.pop("additionalProperties", None)
    return ToolSpec(
        name=name,
        description=inspect.getdoc(tool) or "",
        parameters=_without_titles(schema),
    )


def tool_specs(tools: Mapping[str, Tool]) -> list[ToolSpec]:
    """Native declarations for ``tools``, in registry order."""
    return [tool_spec(name, tool) for name, tool in tools.items()]


__all__ = [
    "AGENT_ID_PARAM",
    "Tool",
    "arguments_model",
    "input_schema",
    "tool_signature",
    "tool_spec",
    "tool_specs",
]
