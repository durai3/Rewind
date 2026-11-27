---
name: clean-api-architecture
description: "Turns a feature request into typed Python interfaces, module boundaries and a short spec. Use when designing a module's public API before any implementation is written."
---

# Clean API Architecture

Use this to turn a feature request into typed Python interfaces and clear module boundaries in the agent_bench software sandbox.

## Procedure
1. Restate the requirement as inputs, outputs, and failure cases. List every edge case explicitly: empty input, zero, negative, boundary values, wrong types.
2. Choose module boundaries. Keep one responsibility per module and import only in one direction. Name modules with lowercase snake_case (`pricing.py`, not `Pricing.py`).
3. Define the public interface first: function or class signatures with full type hints and a one-line docstring each. Keep it small; everything else is private (`_helper`).
4. Specify behaviour for invalid input: raise a specific built-in exception (`ValueError`, `TypeError`, `KeyError`) with a clear message. Never return `None` silently for bad input.
5. Write the spec with `write_spec` in this structure: `## Goal`, `## Interface` (exact signatures), `## Behaviour` (examples as `input -> output`), `## Errors`, `## Out of scope`.

## Implementation rules (Developer)
- Implement exactly the specified signatures; extra public functions need a reason.
- Pure functions where possible: no global state, no I/O unless the spec requires it.
- Standard library only. Never use `eval`, `exec`, `pickle`, or shell commands.
- Run `run_static_audit` on every module you write and fix every issue it reports.

## Constraints
- Write files only through the sandbox tools, as flat relative filenames.
- Do not hardcode secrets, tokens, or passwords.
