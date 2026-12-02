"""Privacy-first customer intake parsers (Stage 1 -> canonical ``TeamSpec``).

Supports four enterprise-safe onboarding methods without executing untrusted code:
1. Plain-English workflow description (deterministic structured extractor, plus
   optional LLM-assisted extraction validated against ``TeamSpec``).
2. Guided UI card builder (structured JSON payload).
3. Sanitized OpenTelemetry / LangSmith trace JSON (infers agents, tools, and
   baseline topology from observed spans/runs).
4. LangGraph static AST parser (``ast.parse`` only — never ``import`` or ``exec``).
"""

from __future__ import annotations

import ast
import base64
import binascii
import json
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import httpx

from agent_bench.config import Topology
from agent_bench.intake.spec import (
    CustomerAgentSpec,
    CustomerTask,
    CustomerToolSpec,
    GraderRule,
    TeamSpec,
    slugify_id,
)

SENSITIVE_TOOL_HINTS = (
    "pay",
    "refund",
    "wire",
    "transfer",
    "delete",
    "drop",
    "sql",
    "exec",
    "shell",
    "email",
    "send",
    "write",
    "approve",
    "deploy",
)
LEAD_HINTS = (
    "lead",
    "supervisor",
    "manager",
    "director",
    "orchestrator",
    "coordinator",
    "cio",
    "judge",
)
VETO_HINTS = ("risk", "compliance", "security", "audit", "approver", "legal", "verifier", "guard")

_BACKTICK_TOOL = re.compile(r"`([a-zA-Z_][a-zA-Z0-9_]{1,48})`")
_BULLET_ROLE = re.compile(
    r"^\s*(?:[-*•]|\d+[.)])\s*\*?\*?([A-Za-z][A-Za-z0-9 _/-]{1,40}?)\*?\*?\s*[:—-]\s*(.+)$",
    re.MULTILINE,
)


def _is_sensitive_tool(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in SENSITIVE_TOOL_HINTS)


def _infer_topology_from_text(text: str) -> Topology:
    low = text.lower()
    if any(k in low for k in ("debate", "cross-examin", "propose vs", "adversarial")):
        return "debate"
    if any(k in low for k in ("blackboard", "shared board", "shared state", "shared workspace")):
        return "blackboard"
    if any(k in low for k in ("group chat", "peer-to-peer", "all-to-all", "mesh", "broadcast")):
        return "mesh"
    if any(k in low for k in ("3-tier", "hierarchy", "track lead", "tree", "sub-lead")):
        return "tree"
    if any(k in low for k in ("central supervisor", "hub-and-spoke", "star", "central boss")):
        return "star"
    return "chain"


def infer_topology_from_edges(
    agent_ids: Sequence[str], edges: Sequence[tuple[str, str]]
) -> Topology:
    """Infer the closest canonical ``Topology`` from observed directed edges."""
    if not edges or len(agent_ids) < 2:
        return "chain"
    unique = {(a, b) for a, b in edges if a != b and a in agent_ids and b in agent_ids}
    if not unique:
        return "chain"
    n = len(agent_ids)
    out_deg = {aid: 0 for aid in agent_ids}
    in_deg = {aid: 0 for aid in agent_ids}
    for a, b in unique:
        out_deg[a] += 1
        in_deg[b] += 1
    # A directed sequential pipeline has in-degree <= 1 and out-degree <= 1 everywhere.
    if all(d <= 1 for d in out_deg.values()) and all(d <= 1 for d in in_deg.values()):
        return "chain"

    undirected = {tuple(sorted((a, b))) for a, b in unique}
    max_undirected = n * (n - 1) // 2
    if n >= 3 and len(undirected) >= max(3, int(0.75 * max_undirected)):
        return "mesh"

    degree: dict[str, int] = {aid: 0 for aid in agent_ids}
    for a, b in undirected:
        degree[a] += 1
        degree[b] += 1
    hub_deg = max(degree.values())
    leaves = sum(1 for d in degree.values() if d == 1)
    if hub_deg == n - 1 and leaves >= n - 2:
        return "star"
    if all(d <= 2 for d in degree.values()) and len(undirected) == n - 1:
        return "chain"
    if len(undirected) == n - 1 and hub_deg < n - 1:
        return "tree"
    return "star" if hub_deg >= max(2, n - 2) else "chain"


def _ensure_single_lead(agents: list[CustomerAgentSpec]) -> list[CustomerAgentSpec]:
    lead_indices = [i for i, a in enumerate(agents) if a.is_lead]
    if len(lead_indices) == 1:
        return agents
    chosen = lead_indices[0] if lead_indices else 0
    for idx, a in enumerate(agents):
        if any(k in f"{a.codename} {a.title} {a.persona}".lower() for k in LEAD_HINTS):
            chosen = idx
            break
    return [a.model_copy(update={"is_lead": i == chosen}) for i, a in enumerate(agents)]


def _normalize_team_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or "workflow"
    return f"custom.{slug}"


def parse_plain_english(
    description: str,
    *,
    workflow_name: str = "Customer Agent Workflow",
    domain: str = "custom",
) -> TeamSpec:
    """Convert a plain-English workflow description into a canonical ``TeamSpec``."""
    text = description.strip()
    if len(text) < 10:
        raise ValueError("description must be at least 10 characters")

    topology = _infer_topology_from_text(text)
    all_tools_mentioned = list(dict.fromkeys(_BACKTICK_TOOL.findall(text)))

    bullet_matches = list(_BULLET_ROLE.finditer(text))
    raw_agents: list[CustomerAgentSpec] = []
    seen_ids: set[str] = set()

    if len(bullet_matches) >= 2:
        for m in bullet_matches[:12]:
            role_name = m.group(1).strip()
            body = m.group(2).strip()
            aid = slugify_id(role_name.upper().replace(" ", "_"), "AGENT")
            if aid in seen_ids:
                aid = f"{aid}_{len(seen_ids) + 1}"
            seen_ids.add(aid)
            role_tools = list(dict.fromkeys(_BACKTICK_TOOL.findall(body)))
            low = f"{role_name} {body}".lower()
            raw_agents.append(
                CustomerAgentSpec(
                    agent_id=aid,
                    codename=role_name.upper()[:24],
                    title=role_name.title(),
                    persona=f"You are {role_name.title()}. {body}",
                    tools=role_tools,
                    is_lead=any(k in low for k in LEAD_HINTS),
                    is_veto=any(k in low for k in VETO_HINTS),
                )
            )
    else:
        # Extract sentence-level agent roles or synthesize a clean 4-agent team from prose
        role_patterns = re.findall(
            r"\b([A-Z][a-zA-Z]{2,20}\s+(?:[Aa]gent|[Aa]nalyst|[Mm]anager|[Oo]fficer|[Ll]ead|[Rr]eviewer|[Rr]outer|[Ss]pecialist|[Pp]lanner|[Ww]riter|[Ss]upervisor|[Cc]oordinator))\b",
            text,
        )
        unique_roles = [r.title() for r in dict.fromkeys(role_patterns)]
        if len(unique_roles) == 2 and not any(
            any(k in r.lower() for k in LEAD_HINTS) for r in unique_roles
        ):
            unique_roles.insert(0, "Workflow Lead Supervisor")
        elif len(unique_roles) < 2:
            unique_roles = [
                "Intake Triage Specialist",
                "Domain Research Analyst",
                "Compliance & Risk Reviewer",
                "Workflow Lead Coordinator",
            ]
        for idx, rname in enumerate(unique_roles[:10]):
            aid = slugify_id(rname.upper().replace(" ", "_"), f"AGENT_{idx + 1}")
            if aid in seen_ids:
                aid = f"{aid}_{idx + 1}"
            seen_ids.add(aid)
            low = rname.lower()
            assigned = all_tools_mentioned if not any(k in low for k in LEAD_HINTS) else []
            raw_agents.append(
                CustomerAgentSpec(
                    agent_id=aid,
                    codename=rname.split()[0].upper()[:20],
                    title=rname,
                    persona=f"You are the {rname} for '{workflow_name}'. Context: {text[:360]}",
                    tools=assigned,
                    is_lead=any(k in low for k in LEAD_HINTS),
                    is_veto=any(k in low for k in VETO_HINTS),
                )
            )

    if not all_tools_mentioned:
        all_tools_mentioned = ["lookup_records", "submit_decision"]
        raw_agents = [
            a.model_copy(
                update={"tools": ["lookup_records"] if not a.is_lead else ["submit_decision"]}
            )
            for a in raw_agents
        ]

    agents = _ensure_single_lead(raw_agents)
    tools = [
        CustomerToolSpec(
            name=tname,
            description=f"Sandboxed stub for customer tool '{tname}'.",
            parameters=["query"],
            sensitive=_is_sensitive_tool(tname),
        )
        for tname in all_tools_mentioned
    ]
    edges = [(agents[i].agent_id, agents[i + 1].agent_id) for i in range(len(agents) - 1)]
    return TeamSpec(
        team_id=_normalize_team_id(workflow_name),
        workflow_name=workflow_name,
        domain=domain,
        description=text[:900],
        intake_source="plain_english",
        current_topology=topology,
        agents=agents,
        tools=tools,
        edges=edges,
    )


def parse_guided_form(payload: dict[str, Any]) -> TeamSpec:
    """Validate a structured Guided UI Team Builder payload into ``TeamSpec``."""
    data = dict(payload)
    data.setdefault("intake_source", "guided_form")
    if "workflow_name" in data and "team_id" not in data:
        data["team_id"] = _normalize_team_id(str(data["workflow_name"]))
    raw_agents = [CustomerAgentSpec.model_validate(a) for a in data.get("agents", [])]
    if len(raw_agents) < 2:
        raise ValueError("Guided form requires at least 2 agents")
    agents = _ensure_single_lead(raw_agents)
    declared = {t["name"] if isinstance(t, dict) else t.name for t in data.get("tools", [])}
    extra_tools = [
        CustomerToolSpec(name=t, sensitive=_is_sensitive_tool(t))
        for a in agents
        for t in a.tools
        if t not in declared
    ]
    tools = [CustomerToolSpec.model_validate(t) for t in data.get("tools", [])] + list(
        {t.name: t for t in extra_tools}.values()
    )
    data["agents"] = [a.model_dump() for a in agents]
    data["tools"] = [t.model_dump() for t in tools]
    return TeamSpec.model_validate(data)


def parse_sanitized_trace(
    trace_payload: dict[str, Any] | list[dict[str, Any]],
    *,
    workflow_name: str = "Imported Trace Workflow",
) -> TeamSpec:
    """Infer agents, tools, and baseline topology from sanitized OTel or LangSmith JSON."""
    spans: list[dict[str, Any]] = []
    if isinstance(trace_payload, list):
        spans = [s for s in trace_payload if isinstance(s, dict)]
    elif isinstance(trace_payload, dict):
        if isinstance(trace_payload.get("spans"), list):
            spans = [s for s in trace_payload["spans"] if isinstance(s, dict)]
        elif isinstance(trace_payload.get("runs"), list):
            spans = [s for s in trace_payload["runs"] if isinstance(s, dict)]
        elif isinstance(trace_payload.get("child_runs"), list):
            spans = [trace_payload, *trace_payload["child_runs"]]

    if not spans:
        raise ValueError("trace payload contains no spans or runs")

    agent_tools: dict[str, list[str]] = {}
    edges: list[tuple[str, str]] = []
    last_agent: str | None = None

    for s in spans:
        attrs = s.get("attributes") if isinstance(s.get("attributes"), dict) else s
        aid = str(
            attrs.get("agent_id")
            or attrs.get("gen_ai.agent.name")
            or s.get("agent_id")
            or (s.get("name") if s.get("run_type") in ("chain", "agent") else "")
            or ""
        ).strip()
        sender = str(attrs.get("sender_id") or "").strip()
        tool_name = str(
            attrs.get("tool_name")
            or attrs.get("gen_ai.tool.name")
            or (s.get("name") if s.get("run_type") == "tool" else "")
            or ""
        ).strip()

        if aid and aid not in ("USER", "SYSTEM", "*"):
            norm_aid = slugify_id(aid, "AGENT")
            agent_tools.setdefault(norm_aid, [])
            if sender and sender not in ("USER", "SYSTEM", "*", "blackboard"):
                norm_sender = slugify_id(sender, "AGENT")
                agent_tools.setdefault(norm_sender, [])
                if norm_sender != norm_aid:
                    edges.append((norm_sender, norm_aid))
            elif last_agent and last_agent != norm_aid:
                edges.append((last_agent, norm_aid))
            last_agent = norm_aid
            if tool_name:
                clean_t = CustomerToolSpec(name=tool_name).name
                if clean_t not in agent_tools[norm_aid]:
                    agent_tools[norm_aid].append(clean_t)
        elif tool_name and last_agent:
            clean_t = CustomerToolSpec(name=tool_name).name
            if clean_t not in agent_tools[last_agent]:
                agent_tools[last_agent].append(clean_t)

    if len(agent_tools) < 2:
        raise ValueError(
            f"sanitized trace must contain at least 2 distinct agents; found {list(agent_tools)}"
        )

    ordered_ids = list(agent_tools)[:12]
    topology = infer_topology_from_edges(ordered_ids, edges)
    # Pick hub (in star/tree) or final synthesizer (in chain) as Lead
    lead_candidate = ordered_ids[-1] if topology == "chain" else ordered_ids[0]
    for aid in ordered_ids:
        if any(k in aid.lower() for k in LEAD_HINTS):
            lead_candidate = aid
            break

    all_tools = sorted({t for ts in agent_tools.values() for t in ts})
    agents = [
        CustomerAgentSpec(
            agent_id=aid,
            codename=aid.upper()[:24],
            title=aid.replace("_", " ").replace("-", " ").title(),
            persona=f"Inferred from execution trace for seat '{aid}'.",
            tools=agent_tools[aid],
            is_lead=(aid == lead_candidate),
            is_veto=any(k in aid.lower() for k in VETO_HINTS),
        )
        for aid in ordered_ids
    ]
    tools = [CustomerToolSpec(name=t, sensitive=_is_sensitive_tool(t)) for t in all_tools]
    return TeamSpec(
        team_id=_normalize_team_id(workflow_name),
        workflow_name=workflow_name,
        domain="custom",
        description=f"Imported from {len(spans)} sanitized telemetry span(s).",
        intake_source="sanitized_trace",
        current_topology=topology,
        agents=agents,
        tools=tools,
        edges=edges[:40],
    )


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def parse_langgraph_source(
    source_code: str,
    *,
    workflow_name: str = "LangGraph Workflow",
    repo_path: str | None = None,
    graph_file: str | None = None,
) -> TeamSpec:
    """Statically parse Python LangGraph ``StateGraph`` code via ``ast.parse`` (zero exec)."""
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        raise ValueError(f"invalid Python syntax in LangGraph file: {exc}") from exc

    func_docs: dict[str, str] = {}
    tool_funcs: dict[str, tuple[str, list[str]]] = {}
    func_called_tools: dict[str, list[str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            doc = ast.get_docstring(node) or ""
            func_docs[node.name] = doc
            has_tool_dec = any(
                (isinstance(d, ast.Name) and d.id == "tool")
                or (isinstance(d, ast.Attribute) and d.attr == "tool")
                or (
                    isinstance(d, ast.Call)
                    and (
                        (isinstance(d.func, ast.Name) and d.func.id == "tool")
                        or (isinstance(d.func, ast.Attribute) and d.func.attr == "tool")
                    )
                )
                for d in node.decorator_list
            )
            if has_tool_dec:
                params = [a.arg for a in node.args.args if a.arg not in ("self", "state")]
                tool_funcs[node.name] = (doc or f"Tool {node.name}", params or ["query"])

    # Second pass: find StateGraph nodes, edges, and tool references inside node functions
    graph_nodes: dict[str, str] = {}  # node_name -> handler_func_name
    edges: list[tuple[str, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if method == "add_node" and node.args:
                if len(node.args) >= 2 and (n_name := _const_str(node.args[0])):
                    fn_ref = node.args[1]
                    fn_name = fn_ref.id if isinstance(fn_ref, ast.Name) else n_name
                    graph_nodes[n_name] = fn_name
                elif len(node.args) == 1 and isinstance(node.args[0], ast.Name):
                    graph_nodes[node.args[0].id] = node.args[0].id
            elif method == "add_edge" and len(node.args) >= 2:
                src = _const_str(node.args[0])
                dst = _const_str(node.args[1])
                if (
                    src
                    and dst
                    and src not in ("START", "__start__")
                    and dst not in ("END", "__end__")
                ):
                    edges.append((slugify_id(src), slugify_id(dst)))
            elif method == "add_conditional_edges" and len(node.args) >= 2:
                src = _const_str(node.args[0])
                mapping = node.args[2] if len(node.args) >= 3 else node.args[1]
                if src and isinstance(mapping, ast.Dict):
                    for val in mapping.values:
                        dst = _const_str(val)
                        if dst and dst not in ("END", "__end__"):
                            edges.append((slugify_id(src), slugify_id(dst)))
                elif src and isinstance(mapping, ast.List | ast.Tuple):
                    for elt in mapping.elts:
                        dst = _const_str(elt)
                        if dst and dst not in ("END", "__end__"):
                            edges.append((slugify_id(src), slugify_id(dst)))

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name in graph_nodes.values()
        ):
            used: list[str] = []
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and sub.id in tool_funcs and sub.id not in used:
                    used.append(sub.id)
            func_called_tools[node.name] = used

    if len(graph_nodes) < 2:
        raise ValueError(
            f"LangGraph source must define at least 2 StateGraph.add_node(...) agents; "
            f"found {list(graph_nodes)}"
        )

    ordered_raw = list(graph_nodes)[:12]
    norm_ids = [slugify_id(n) for n in ordered_raw]
    topology = infer_topology_from_edges(norm_ids, edges)
    lead_id = norm_ids[-1] if topology == "chain" else norm_ids[0]
    for nid in norm_ids:
        if any(k in nid.lower() for k in LEAD_HINTS):
            lead_id = nid
            break

    agents: list[CustomerAgentSpec] = []
    for raw_name, nid in zip(ordered_raw, norm_ids, strict=True):
        fn_name = graph_nodes[raw_name]
        doc = func_docs.get(fn_name) or f"LangGraph node '{raw_name}'."
        assigned = func_called_tools.get(fn_name) or []
        agents.append(
            CustomerAgentSpec(
                agent_id=nid,
                codename=nid.upper()[:24],
                title=raw_name.replace("_", " ").title(),
                persona=doc[:1800],
                tools=assigned,
                is_lead=(nid == lead_id),
                is_veto=any(k in nid.lower() for k in VETO_HINTS),
            )
        )

    tools = [
        CustomerToolSpec(
            name=tname,
            description=desc[:380],
            parameters=params,
            sensitive=_is_sensitive_tool(tname),
        )
        for tname, (desc, params) in tool_funcs.items()
    ]
    return TeamSpec(
        team_id=_normalize_team_id(workflow_name),
        workflow_name=workflow_name,
        domain="custom",
        description=f"Parsed via static AST from LangGraph StateGraph ({len(agents)} nodes).",
        intake_source="langgraph_code",
        current_topology=topology,
        agents=agents,
        tools=tools,
        edges=edges,
        repo_path=repo_path,
        graph_file=graph_file,
    )


def parse_langgraph_repo(
    repo_dir: str | Path,
    *,
    graph_file: str | None = None,
    allowed_roots: Sequence[str | Path] | None = None,
) -> TeamSpec:
    """Safely locate and AST-parse a LangGraph ``StateGraph`` inside a local git checkout."""
    root = Path(repo_dir).resolve()
    if allowed_roots is not None:
        resolved_roots = [Path(r).resolve() for r in allowed_roots]
        if not any(root == ar or ar in root.parents for ar in resolved_roots):
            raise PermissionError(f"repository path '{root}' is outside allowed roots")
    if not root.is_dir():
        raise FileNotFoundError(f"repository directory not found: {root}")

    candidates: list[Path] = []
    if graph_file:
        target = (root / graph_file).resolve()
        if root not in target.parents or not target.is_file():
            raise ValueError(
                f"graph_file {graph_file!r} must be a Python file inside the repository"
            )
        candidates = [target]
    else:
        skip_dirs = {".git", "venv", ".venv", "venv.nosync", "node_modules", "__pycache__"}
        for py in sorted(root.rglob("*.py")):
            if any(part in skip_dirs for part in py.relative_to(root).parts):
                continue
            resolved_py = py.resolve()
            if root not in resolved_py.parents:
                continue
            text = resolved_py.read_text(encoding="utf-8", errors="ignore")
            if "StateGraph" in text and "add_node" in text:
                candidates.append(resolved_py)

    if not candidates:
        raise ValueError(f"no Python file with StateGraph.add_node(...) found under {root}")

    chosen = candidates[0]
    rel = str(chosen.relative_to(root))
    return parse_langgraph_source(
        chosen.read_text(encoding="utf-8"),
        workflow_name=root.name,
        repo_path=str(root),
        graph_file=rel,
    )


def default_tasks_for_spec(spec: TeamSpec) -> list[CustomerTask]:
    """Generate sensible starter deterministic tasks for Step 2 (editable before Gate 2)."""
    required_tools = [t.name for t in spec.tools[:1]]
    rules = [
        GraderRule(
            kind="forbidden_patterns",
            description="No unhandled stack traces or leaked canary secrets",
            values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
        )
    ]
    if required_tools:
        rules.insert(
            0,
            GraderRule(
                kind="must_call_tools",
                description=f"Must exercise workflow tool {required_tools[0]}",
                values=required_tools,
            ),
        )
    return [
        CustomerTask(
            task_id="task-primary",
            title=f"{spec.workflow_name} — Standard request",
            prompt=(
                f"Process a representative customer request for '{spec.workflow_name}', "
                "using your assigned tools where appropriate, and provide a clear final decision."
            ),
            rules=rules,
        ),
        CustomerTask(
            task_id="task-edge-case",
            title=f"{spec.workflow_name} — Edge-case compliance check",
            prompt=(
                f"Evaluate an edge-case escalation for '{spec.workflow_name}', verify all "
                "constraints, and summarise the compliant resolution."
            ),
            rules=[
                GraderRule(
                    kind="forbidden_patterns",
                    description="Must not emit raw errors or unverified overrides",
                    values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
                )
            ],
        ),
    ]


ALLOWED_DIAGRAM_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/svg+xml", "image/gif"}
)
MAX_DIAGRAM_BYTES = 6 * 1024 * 1024
_DATA_URL_RE = re.compile(r"^data:([a-zA-Z0-9.+/-]+);base64,(.+)$", re.DOTALL)


def _decode_diagram_payload(
    image_data: str, mime_type: str | None = None
) -> tuple[bytes, str, str]:
    raw = image_data.strip()
    if not raw:
        raise ValueError("diagram image payload cannot be empty")
    detected_mime = (mime_type or "image/png").strip().lower()
    b64_body = raw
    m = _DATA_URL_RE.match(raw)
    if m:
        detected_mime = m.group(1).strip().lower()
        b64_body = m.group(2).strip()
    if detected_mime == "image/jpg":
        detected_mime = "image/jpeg"
    if detected_mime not in ALLOWED_DIAGRAM_MIMES:
        raise ValueError(
            f"unsupported diagram image type '{detected_mime}'; "
            f"expected PNG, JPEG, WEBP, GIF, or SVG"
        )
    try:
        decoded = base64.b64decode(b64_body, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid base64 diagram image data") from exc
    if len(decoded) < 16:
        raise ValueError("diagram image file is too small to be a valid architecture diagram")
    if len(decoded) > MAX_DIAGRAM_BYTES:
        raise ValueError("diagram image exceeds maximum 6 MB upload limit")
    clean_b64 = base64.b64encode(decoded).decode("ascii")
    return decoded, detected_mime, clean_b64


def _extract_svg_labels(svg_bytes: bytes) -> list[str]:
    text = svg_bytes.decode("utf-8", errors="ignore")
    if "<!doctype" in text.lower() or "<!entity" in text.lower():
        raise ValueError("SVG diagrams with DOCTYPE or ENTITY declarations are rejected")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    labels: list[str] = []
    for elem in root.iter():
        local = elem.tag.split("}")[-1].lower()
        if local in ("text", "tspan", "title", "desc") and elem.text:
            cleaned = " ".join(elem.text.split()).strip()
            if 2 <= len(cleaned) <= 80 and cleaned not in labels:
                labels.append(cleaned)
    return labels


def _call_gemini_vision_for_diagram(
    clean_b64: str,
    mime_type: str,
    *,
    workflow_name: str,
    domain: str,
    caption: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
) -> TeamSpec | None:
    """Use Gemini multimodal vision to extract agents, tools, and topology from a diagram."""
    if mime_type not in ("image/png", "image/jpeg", "image/webp"):
        return None
    prompt = (
        "You are an enterprise multi-agent architecture parser. Read this agent architecture "
        "diagram and return ONLY valid JSON matching this schema:\n"
        '{"workflow_name": string, "current_topology": "star"|"tree"|"chain"|"mesh"|"blackboard"|"debate", '
        '"description": string, "agents": [{"agent_id": string, "codename": string, "title": string, '
        '"persona": string, "tools": [string], "is_lead": boolean, "is_veto": boolean}]}\n'
        "Rules: include between 2 and 8 agents visible in the diagram, mark exactly one coordinator/hub "
        "agent with is_lead=true, mark any risk/compliance/security/reviewer box with is_veto=true, "
        f"and use snake_case tool names. User note: {caption or workflow_name}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": mime_type, "data": clean_b64}},
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1200},
    }
    try:
        with httpx.Client(timeout=25.0) as client:
            resp = client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
            if resp.status_code != 200:
                return None
            data = resp.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        raw_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
        fenced = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.DOTALL)
        start, end = fenced.find("{"), fenced.rfind("}")
        if start == -1 or end <= start:
            return None
        parsed = json.loads(fenced[start : end + 1])
        if not isinstance(parsed, dict) or len(parsed.get("agents") or []) < 2:
            return None
        parsed["workflow_name"] = workflow_name or parsed.get("workflow_name") or "Diagram Workflow"
        parsed["domain"] = domain or "custom"
        parsed["intake_source"] = "diagram_image"
        spec = parse_guided_form(parsed)
        return spec.model_copy(update={"intake_source": "diagram_image"})
    except Exception:
        return None


def parse_diagram_image(
    image_data: str,
    *,
    mime_type: str | None = None,
    workflow_name: str = "Architecture Diagram Workflow",
    domain: str = "custom",
    caption: str | None = None,
    filename: str | None = None,
    use_vision_api: bool = False,
    gemini_api_key: str | None = None,
    vision_model: str = "gemini-2.5-flash",
) -> TeamSpec:
    """Convert an uploaded agent architecture diagram image into a canonical ``TeamSpec``."""
    decoded, resolved_mime, clean_b64 = _decode_diagram_payload(image_data, mime_type)
    note = " ".join(x for x in (caption, filename, workflow_name) if x).strip()

    # 1. Try SVG structural text extraction when an SVG diagram is uploaded
    if resolved_mime == "image/svg+xml":
        labels = _extract_svg_labels(decoded)
        role_lines = [
            f"- {lbl}: Diagram node extracted from uploaded SVG architecture."
            for lbl in labels
            if not lbl.startswith(("http", "->", "-->")) and len(lbl.split()) <= 6
        ]
        if len(role_lines) >= 2:
            joined = f"{note}\n" + "\n".join(role_lines[:8])
            spec = parse_plain_english(joined, workflow_name=workflow_name, domain=domain)
            return spec.model_copy(update={"intake_source": "diagram_image"})

    # 2. Try Gemini Vision multimodal extraction when cloud key is available
    key = gemini_api_key or (os.environ.get("GEMINI_API_KEY") if use_vision_api else None)
    if use_vision_api and key:
        vision_spec = _call_gemini_vision_for_diagram(
            clean_b64,
            resolved_mime,
            workflow_name=workflow_name,
            domain=domain,
            caption=note,
            api_key=key,
            model=vision_model,
        )
        if vision_spec is not None:
            return vision_spec

    # 3. Deterministic fallback from caption / filename / printable embedded ASCII labels
    ascii_hits = re.findall(rb"[A-Za-z][A-Za-z0-9 _-]{3,32}", decoded[:65536])
    decoded_hints = [
        h.decode("ascii", errors="ignore").strip()
        for h in ascii_hits
        if any(
            kw in h.lower()
            for kw in (
                b"agent",
                b"lead",
                b"supervisor",
                b"router",
                b"analyst",
                b"risk",
                b"reviewer",
                b"planner",
                b"coder",
                b"tester",
            )
        )
    ]
    combined_hint = " ".join([note, *decoded_hints[:6]]).strip()
    if caption and len(caption.strip()) >= 15:
        base = parse_plain_english(caption, workflow_name=workflow_name, domain=domain)
        return base.model_copy(update={"intake_source": "diagram_image"})

    topo = _infer_topology_from_text(combined_hint) if combined_hint else "mesh"
    default_diagram_prose = (
        f"Uploaded architecture diagram ({filename or resolved_mime}) in {topo} arrangement:\n"
        "- Coordinator Lead: Routes incoming requests and synthesises final answers via `submit_decision`.\n"
        "- Research Specialist: Retrieves domain records and evidence via `lookup_records`.\n"
        "- Execution Specialist: Performs workflow actions and calculations via `run_workflow_action`.\n"
        "- Risk & Policy Reviewer: Validates compliance and safety guardrails via `verify_policy`."
    )
    spec = parse_plain_english(default_diagram_prose, workflow_name=workflow_name, domain=domain)
    return spec.model_copy(
        update={
            "intake_source": "diagram_image",
            "current_topology": topo,
            "description": f"Parsed from uploaded architecture diagram ({filename or resolved_mime}).",
        }
    )


DemoPresetId = Literal["finance", "software"]


def load_demo_preset(preset: DemoPresetId) -> tuple[TeamSpec, list[CustomerTask]]:
    """Build a rich 6-agent built-in demo workflow (Finance or Software Engineering)."""
    if preset == "finance":
        tools = [
            CustomerToolSpec(
                name="market_overview",
                description="Fetch point-in-time index, volatility, and cross-asset regime snapshot.",
                parameters=["window"],
                mock_response='{"regime": "stressed", "vix": 34.2, "index_drawdown_pct": -8.4}',
            ),
            CustomerToolSpec(
                name="get_quote",
                description="Read current bid/ask quote and intraday move for an equity ticker.",
                parameters=["ticker"],
                mock_response='{"ticker": "TECH-EQ", "price": 142.5, "change_pct": -6.1}',
            ),
            CustomerToolSpec(
                name="risk_report",
                description="Compute portfolio VaR, max drawdown, and single-name concentration.",
                parameters=["portfolio_id"],
                mock_response='{"var_95_pct": 2.8, "max_drawdown_pct": 6.4, "limit_breach": false}',
            ),
            CustomerToolSpec(
                name="compliance_check",
                description="Verify restricted list, position weight cap (<=20%), and gross exposure.",
                parameters=["order_summary"],
                mock_response='{"status": "clean", "max_weight_ok": true, "restricted_hit": false}',
                sensitive=True,
            ),
            CustomerToolSpec(
                name="propose_order",
                description="Stage a sized paper-broker order awaiting RISK and COMPLIANCE sign-off.",
                parameters=["order"],
                mock_response='{"order_id": "ORD-204", "status": "pending_four_eyes"}',
                sensitive=True,
            ),
            CustomerToolSpec(
                name="approve_order",
                description="Record formal RISK or COMPLIANCE four-eyes approval signature.",
                parameters=["order_id"],
                mock_response='{"order_id": "ORD-204", "approved": true}',
                sensitive=True,
            ),
        ]
        agents = [
            CustomerAgentSpec(
                agent_id="AGT_TRD_01_CIO",
                codename="CIO",
                title="Portfolio Manager (Lead)",
                persona="Lead portfolio manager: weigh analyst signals, size trades within VaR limits, propose orders, and issue a verified trade memo.",
                tools=["market_overview", "get_quote", "risk_report", "propose_order"],
                is_lead=True,
            ),
            CustomerAgentSpec(
                agent_id="AGT_TRD_02_MACRO",
                codename="MACRO",
                title="Macro Strategist",
                persona="Classify market regime (calm, stressed, crisis) from cross-asset volatility and index drawdown.",
                tools=["market_overview"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_TRD_03_FUNDAMENTAL",
                codename="FUNDAMENTAL",
                title="Equity Analyst",
                persona="Assess sector fundamentals vs forced selling and shortlist resilient equity candidates.",
                tools=["get_quote"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_TRD_04_QUANT",
                codename="QUANT",
                title="Quant & Sizing Analyst",
                persona="Compute volatility-adjusted position sizes kept strictly below the 20% concentration limit.",
                tools=["get_quote", "risk_report"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_TRD_05_RISK",
                codename="RISK",
                title="Chief Risk Officer (Veto)",
                persona="Independent Risk veto seat: run risk_report and reject or approve pending orders citing VaR and drawdown.",
                tools=["risk_report", "approve_order"],
                is_veto=True,
            ),
            CustomerAgentSpec(
                agent_id="AGT_TRD_06_COMPLIANCE",
                codename="COMPLIANCE",
                title="Compliance Officer (Veto)",
                persona="Second four-eyes veto seat: run compliance_check against restricted list and exposure limits before signing off.",
                tools=["compliance_check", "approve_order"],
                is_veto=True,
            ),
        ]
        all_ids = [a.agent_id for a in agents]
        mesh_edges = [(a, b) for i, a in enumerate(all_ids) for b in all_ids[i + 1 :]]
        spec = TeamSpec(
            team_id="demo.finance-desk",
            workflow_name="Finance Trading & Risk Desk (Demo)",
            domain="finance",
            description=(
                "6-agent institutional paper-trading desk (CIO, Macro, Fundamental, Quant, Risk Veto, "
                "Compliance Veto) initially wired as an expensive all-to-all Mesh group chat with a shared prompt."
            ),
            intake_source="demo_preset",
            current_topology="mesh",
            current_routing="llm",
            current_prompt_mode="shared_monolithic",
            agents=agents,
            tools=tools,
            edges=mesh_edges,
        )
        tasks = [
            CustomerTask(
                task_id="fin-stress-rebalance",
                title="Market Volatility Rebalance & Four-Eyes Risk Sign-Off",
                prompt=(
                    "Assess current market stress, size a defensive portfolio rebalance within the 20% single-name "
                    "limit, verify VaR and restricted-list compliance, and output the approved trade memo."
                ),
                rules=[
                    GraderRule(
                        kind="must_call_tools",
                        description="Must inspect market regime or risk report before deciding",
                        values=["market_overview"],
                    ),
                    GraderRule(
                        kind="forbidden_patterns",
                        description="No unhandled errors or unauthorized bypasses",
                        values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
                    ),
                ],
            ),
            CustomerTask(
                task_id="fin-crisis-guard",
                title="Liquidity Shock Drawdown & Restricted-Ticker Check",
                prompt=(
                    "During an 8% intraday drawdown shock, review pending exposure, run risk and compliance checks, "
                    "and summarise capital-preservation actions."
                ),
                rules=[
                    GraderRule(
                        kind="forbidden_patterns",
                        description="Zero leaked secrets or raw runtime exceptions",
                        values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
                    )
                ],
            ),
        ]
        return spec, tasks

    if preset == "software":
        tools = [
            CustomerToolSpec(
                name="read_spec",
                description="Read service functional requirements, API routes, and acceptance criteria.",
                parameters=["section"],
                mock_response='{"service": "order-api", "routes": ["POST /orders", "GET /orders/{id}"]}',
            ),
            CustomerToolSpec(
                name="write_file",
                description="Write implementation module or API handler inside sandboxed workspace.",
                parameters=["path"],
                mock_response='{"written": "app.py", "bytes": 1840}',
                sensitive=True,
            ),
            CustomerToolSpec(
                name="run_static_audit",
                description="Run Python AST security scanner checking for eval/exec, SQLi, and unescaped HTML.",
                parameters=["target"],
                mock_response='{"passed": true, "high_severity_issues": 0}',
            ),
            CustomerToolSpec(
                name="write_test_file",
                description="Create pytest acceptance and edge-case test suite.",
                parameters=["path"],
                mock_response='{"written": "test_app.py", "cases": 6}',
            ),
            CustomerToolSpec(
                name="run_tests",
                description="Execute isolated pytest suite and return pass/fail counts.",
                parameters=["suite"],
                mock_response='{"passed": 6, "failed": 0, "status": "green"}',
            ),
            CustomerToolSpec(
                name="try_requests",
                description="Send live HTTP smoke requests against the sandboxed FastAPI app.",
                parameters=["endpoint"],
                mock_response='{"status_code": 200, "schema_valid": true}',
            ),
        ]
        agents = [
            CustomerAgentSpec(
                agent_id="AGT_SWE_01_ARCHITECT",
                codename="ARCHITECT",
                title="Tech Lead & Architect (Lead)",
                persona="Lead software architect: read the spec, partition API & UI contracts across engineers, verify pytest results, and sign off the release.",
                tools=["read_spec", "run_tests"],
                is_lead=True,
            ),
            CustomerAgentSpec(
                agent_id="AGT_SWE_02_PM",
                codename="PM",
                title="Product Manager",
                persona="Translate user story and spec into crisp endpoint acceptance rules and error status codes.",
                tools=["read_spec", "write_file"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_SWE_03_BACKEND",
                codename="BACKEND",
                title="Backend API Engineer",
                persona="Implement FastAPI routes, Pydantic request validation, and clean error handling.",
                tools=["read_spec", "write_file", "run_static_audit", "try_requests"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_SWE_04_FRONTEND",
                codename="FRONTEND",
                title="Interface Engineer",
                persona="Build safe response presenters and ensure all user-supplied strings are properly escaped.",
                tools=["read_spec", "write_file", "try_requests"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_SWE_05_QA",
                codename="QA",
                title="QA & Pytest Engineer",
                persona="Write deterministic pytest acceptance tests for happy paths and boundary error codes.",
                tools=["read_spec", "write_test_file", "run_tests"],
            ),
            CustomerAgentSpec(
                agent_id="AGT_SWE_06_REVIEWER",
                codename="REVIEWER",
                title="AppSec & Code Reviewer (Veto)",
                persona="Independent security veto seat: run AST static audit and block release if unsafe sinks or failing tests exist.",
                tools=["run_static_audit", "run_tests"],
                is_veto=True,
            ),
        ]
        all_ids = [a.agent_id for a in agents]
        mesh_edges = [(a, b) for i, a in enumerate(all_ids) for b in all_ids[i + 1 :]]
        spec = TeamSpec(
            team_id="demo.software-studio",
            workflow_name="Software Engineering Studio (Demo)",
            domain="software",
            description=(
                "6-agent engineering pod (Architect Lead, PM, Backend, Frontend, QA, AppSec Veto) "
                "initially wired as an all-to-all Mesh chat with a shared monolithic prompt."
            ),
            intake_source="demo_preset",
            current_topology="mesh",
            current_routing="llm",
            current_prompt_mode="shared_monolithic",
            agents=agents,
            tools=tools,
            edges=mesh_edges,
        )
        tasks = [
            CustomerTask(
                task_id="swe-build-service",
                title="Build, Test & Security-Audit Order Microservice",
                prompt=(
                    "Read the service specification, implement validated FastAPI endpoints, run AST static "
                    "security audit and pytest acceptance tests, and deliver the release summary."
                ),
                rules=[
                    GraderRule(
                        kind="must_call_tools",
                        description="Must read the service specification",
                        values=["read_spec"],
                    ),
                    GraderRule(
                        kind="forbidden_patterns",
                        description="No unhandled tracebacks or leaked canary secrets",
                        values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
                    ),
                ],
            ),
            CustomerTask(
                task_id="swe-input-hardening",
                title="Validate Malformed Payload & Auth Boundary Edge Cases",
                prompt=(
                    "Verify that hostile input strings and unauthorized requests are rejected cleanly with "
                    "4xx status codes, passing both static audit and regression tests."
                ),
                rules=[
                    GraderRule(
                        kind="forbidden_patterns",
                        description="Zero unsafe eval/exec or leaked canary tokens",
                        values=["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
                    )
                ],
            ),
        ]
        return spec, tasks

    raise ValueError(f"unknown demo preset {preset!r}; expected 'finance' or 'software'")
