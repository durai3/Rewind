// agent_bench Flight Recorder: charts, live benchmark triggering, time-travel
// replay, and domain artifact rendering. All dynamic text is set through
// textContent, never innerHTML: span previews contain raw model output.
"use strict";

const TOPOLOGIES = ["star", "mesh", "tree", "chain", "blackboard", "debate"];
const DETERMINISTIC_TOPOLOGIES = new Set(["star", "tree"]);
const DOMAIN_COLORS = { security: "#22d3ee", finance: "#34d399", software: "#a78bfa" };
const ROUTING_COLORS = { llm: "#22d3ee", deterministic: "#34d399" };

const state = {
  summary: null,
  runs: [],
  selectedRunId: null,
  replay: null,
  step: 0,
  timer: null,
  charts: {},
  cy: null,
};

const $ = (id) => document.getElementById(id);

// -- tiny safe DOM helpers ------------------------------------------------------

function el(tag, className = "", text = null, children = []) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== null && text !== undefined) node.textContent = String(text);
  for (const child of children) if (child) node.appendChild(child);
  return node;
}

function badge(text, tone) {
  const tones = {
    good: "bg-emerald-500/15 text-emerald-300 ring-emerald-500/40",
    bad: "bg-rose-500/15 text-rose-300 ring-rose-500/40",
    warn: "bg-amber-500/15 text-amber-300 ring-amber-500/40",
    info: "bg-cyan-500/15 text-cyan-300 ring-cyan-500/40",
    muted: "bg-slate-700/40 text-slate-300 ring-slate-600/60",
  };
  return el("span", `inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ${tones[tone] || tones.muted}`, text);
}

function stat(label, value, sub = "") {
  return el("div", "card p-4", null, [
    el("div", "text-xs uppercase tracking-wide text-slate-400", label),
    el("div", "mt-2 text-2xl font-semibold", value),
    sub ? el("div", "mt-1 text-xs text-slate-500", sub) : null,
  ]);
}

function codeBlock(text, maxHeight = "max-h-96") {
  return el("pre", `code ${maxHeight} overflow-auto rounded-md bg-slate-950 p-3 font-mono text-xs text-slate-300 ring-1 ring-slate-800`, text);
}

function section(title, children) {
  return el("div", "card p-4", null, [el("div", "mb-3 text-sm font-medium", title), ...children]);
}

const pct = (v, digits = 1) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(digits)}%`);
const num = (v, digits = 0) => (v === null || v === undefined ? "–" : Number(v).toLocaleString(undefined, { maximumFractionDigits: digits }));
const comboLabel = (g) => (g.routing_mode === "deterministic" ? `${g.topology} · det` : g.topology);

function toast(message, tone = "info") {
  const node = $("toast");
  node.textContent = message;
  node.className = `pb-2 text-xs ${tone === "bad" ? "text-rose-300" : tone === "good" ? "text-emerald-300" : "text-cyan-300"}`;
}

async function getJSON(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail || detail; } catch (_) { /* not JSON */ }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return response.json();
}

// -- views ------------------------------------------------------------------------

const VIEWS = ["overview", "replay", "artifacts"];

function parseHash() {
  const [view, runId, step] = decodeURIComponent(location.hash.slice(1)).split(":");
  return { view: VIEWS.includes(view) ? view : "overview", runId: runId || null, step: step ? Number(step) : 0 };
}

function updateHash() {
  const view = document.querySelector(".tab.tab-active")?.dataset.view || "overview";
  const parts = [view];
  if (view !== "overview" && state.selectedRunId) {
    parts.push(state.selectedRunId);
    if (view === "replay" && state.step) parts.push(String(state.step));
  }
  history.replaceState(null, "", `#${parts.join(":")}`);
}

function showView(name) {
  for (const view of document.querySelectorAll(".view")) view.classList.toggle("hidden", view.id !== `view-${name}`);
  for (const tab of document.querySelectorAll(".tab")) tab.classList.toggle("tab-active", tab.dataset.view === name);
  if (name === "replay" && state.cy) { state.cy.resize(); state.cy.fit(undefined, 30); }
  updateHash();
}

// -- overview ---------------------------------------------------------------------

function renderKPIs(summary) {
  const empty = summary.total_runs === 0;
  $("empty-state").classList.toggle("hidden", !empty);
  $("kpi-runs").textContent = num(summary.total_runs);
  $("kpi-runs-sub").textContent = summary.failed_runs ? `${summary.failed_runs} failed` : "all runs succeeded";
  $("kpi-accuracy").textContent = pct(summary.overall_avg_accuracy);
  $("kpi-accuracy-sub").textContent = summary.best_topology_by_accuracy
    ? `best: ${comboLabel(summary.best_topology_by_accuracy)} (${pct(summary.best_topology_by_accuracy.avg_accuracy_score)})`
    : "";
  const savings = summary.hybrid_savings || {};
  $("kpi-savings").textContent = savings.overall_pct === null || savings.overall_pct === undefined ? "–" : `${savings.overall_pct.toFixed(1)}%`;
  const parts = Object.entries(savings.by_topology || {})
    .filter(([, v]) => v)
    .map(([t, v]) => `${t} ${v.savings_pct.toFixed(1)}%`);
  $("kpi-savings-sub").textContent = parts.length ? `deterministic vs llm · ${parts.join(" · ")}` : "needs llm + deterministic runs on star/tree";
  const cheapest = summary.cheapest_topology;
  $("kpi-cheapest").textContent = cheapest ? comboLabel(cheapest) : "–";
  $("kpi-cheapest-sub").textContent = cheapest ? `${num(cheapest.avg_tokens)} avg tokens · ${pct(cheapest.avg_accuracy_score)} accuracy` : "";
}

function sortedCombos(groups) {
  return [...groups].sort((a, b) =>
    TOPOLOGIES.indexOf(a.topology) - TOPOLOGIES.indexOf(b.topology) || a.routing_mode.localeCompare(b.routing_mode));
}

function replaceChart(key, canvasId, config) {
  if (state.charts[key]) state.charts[key].destroy();
  state.charts[key] = new Chart($(canvasId), config);
}

function renderCharts(summary) {
  if (typeof Chart === "undefined") return;
  Chart.defaults.color = "#94a3b8";
  Chart.defaults.borderColor = "rgba(148,163,184,0.12)";
  Chart.defaults.font.family = "Inter, ui-sans-serif, system-ui";

  const combos = sortedCombos(summary.by_topology);
  const labels = combos.map(comboLabel);
  const domains = [...new Set(summary.groups.map((g) => g.domain))].sort();

  replaceChart("accuracy", "chart-accuracy", {
    type: "bar",
    data: {
      labels,
      datasets: domains.map((domain) => ({
        label: domain,
        backgroundColor: DOMAIN_COLORS[domain] || "#94a3b8",
        borderRadius: 4,
        data: combos.map((c) => {
          const g = summary.groups.find((x) => x.domain === domain && x.topology === c.topology && x.routing_mode === c.routing_mode);
          return g ? g.avg_accuracy_score : null;
        }),
      })),
    },
    options: {
      maintainAspectRatio: false,
      scales: { y: { min: 0, max: 1, ticks: { callback: (v) => `${Math.round(v * 100)}%` } } },
      plugins: { tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${pct(ctx.raw)}` } } },
    },
  });

  replaceChart("cost", "chart-cost", {
    type: "scatter",
    data: {
      datasets: ["llm", "deterministic"].map((mode) => ({
        label: mode,
        backgroundColor: ROUTING_COLORS[mode],
        pointRadius: 7,
        pointHoverRadius: 9,
        data: combos.filter((c) => c.routing_mode === mode).map((c) => ({ x: c.avg_tokens, y: c.avg_duration_ms, label: comboLabel(c) })),
      })),
    },
    options: {
      maintainAspectRatio: false,
      scales: {
        x: { title: { display: true, text: "avg total tokens" } },
        y: { title: { display: true, text: "avg duration (ms)" } },
      },
      plugins: { tooltip: { callbacks: { label: (ctx) => `${ctx.raw.label}: ${num(ctx.raw.x)} tokens, ${num(ctx.raw.y, 1)} ms` } } },
    },
  });

  replaceChart("hops", "chart-hops", {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: "avg hops",
        data: combos.map((c) => c.avg_hops),
        backgroundColor: combos.map((c) => ROUTING_COLORS[c.routing_mode]),
        borderRadius: 4,
      }],
    },
    options: { maintainAspectRatio: false, plugins: { legend: { display: false } } },
  });
}

function renderRunsTable(runs) {
  const body = $("runs-body");
  body.replaceChildren();
  for (const run of runs.slice(0, 100)) {
    const row = el("tr", "cursor-pointer hover:bg-slate-800/60", null, [
      el("td", "px-4 py-2 font-mono text-xs text-slate-400", run.timestamp_utc.replace("T", " ").slice(0, 19)),
      el("td", "px-4 py-2", run.domain),
      el("td", "px-4 py-2", run.topology),
      el("td", "px-4 py-2 text-slate-400", run.routing_mode),
      el("td", "px-4 py-2 text-right font-mono", num(run.total_hops)),
      el("td", "px-4 py-2 text-right font-mono", num(run.total_tokens)),
      el("td", "px-4 py-2 text-right font-mono", run.duration_ms === null ? "–" : `${num(run.duration_ms, 1)} ms`),
      el("td", "px-4 py-2 text-right font-mono", pct(run.accuracy_score, 0)),
      el("td", "px-4 py-2", null, [badge(run.status, run.status === "ok" ? "good" : "bad")]),
    ]);
    row.addEventListener("click", () => { selectRun(run.run_id); showView("replay"); });
    body.appendChild(row);
  }
}

function renderRunPickers(runs) {
  for (const picker of document.querySelectorAll(".run-picker")) {
    picker.replaceChildren();
    if (!runs.length) picker.appendChild(el("option", "", "No runs recorded yet"));
    for (const run of runs) {
      const option = el("option", "", `${run.timestamp_utc.slice(0, 19)} · ${run.domain}/${run.topology}/${run.routing_mode} · acc ${pct(run.accuracy_score, 0)} · ${run.run_id.slice(0, 8)}`);
      option.value = run.run_id;
      picker.appendChild(option);
    }
    if (state.selectedRunId) picker.value = state.selectedRunId;
  }
}

async function refresh() {
  const [health, summary, runs] = await Promise.all([getJSON("/api/health"), getJSON("/api/summary"), getJSON("/api/runs")]);
  $("db-status").textContent = `${health.db_path}${health.db_exists ? "" : " (not created yet)"}${health.read_only ? " · read-only" : ""}`;
  $("btn-trigger").disabled = health.read_only;
  state.summary = summary;
  state.runs = runs;
  renderKPIs(summary);
  renderCharts(summary);
  renderRunsTable(runs);
  if (!state.selectedRunId && runs.length) state.selectedRunId = runs[0].run_id;
  renderRunPickers(runs);
  if (state.selectedRunId) await loadReplay(state.selectedRunId);
}

// -- live trigger -----------------------------------------------------------------

function syncRoutingOptions() {
  const topology = $("sel-topology").value;
  const deterministic = $("sel-routing").querySelector('option[value="deterministic"]');
  deterministic.disabled = !DETERMINISTIC_TOPOLOGIES.has(topology);
  if (deterministic.disabled && $("sel-routing").value === "deterministic") $("sel-routing").value = "llm";
}

async function triggerRun(event) {
  event.preventDefault();
  const button = $("btn-trigger");
  const payload = {
    domain: $("sel-domain").value,
    topology: $("sel-topology").value,
    routing_mode: $("sel-routing").value,
    provider: "mock",
  };
  button.disabled = true;
  button.textContent = "Running…";
  toast(`Running ${payload.domain}/${payload.topology}/${payload.routing_mode}…`);
  try {
    const result = await getJSON("/api/runs/trigger", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.selectedRunId = result.run_id;
    await refresh();
    if (result.status === "ok") {
      toast(`Run ${result.run_id.slice(0, 8)} done · accuracy ${pct(result.summary.accuracy_score, 0)} · ${num(result.summary.total_tokens)} tokens`, "good");
    } else {
      toast(`Run ${result.run_id.slice(0, 8)} failed: ${result.error}`, "bad");
    }
  } catch (error) {
    toast(`Trigger failed: ${error.message}`, "bad");
  } finally {
    button.disabled = false;
    button.textContent = "Run Live Benchmark";
  }
}

// -- time-travel replay -----------------------------------------------------------

const CY_STYLE = [
  { selector: "node", style: {
    "background-color": "#1e293b", "border-color": "#475569", "border-width": 2, shape: "round-rectangle",
    width: "label", height: 34, padding: "10px", label: "data(label)", color: "#e2e8f0",
    "font-size": 11, "font-family": "JetBrains Mono, monospace", "text-valign": "center", "text-halign": "center",
  } },
  { selector: 'node[kind = "system"]', style: { shape: "diamond", width: 52, height: 52, "background-color": "#451a03", "border-color": "#f59e0b", color: "#fcd34d" } },
  { selector: 'node[kind = "shared_memory"]', style: { shape: "hexagon", "background-color": "#2e1065", "border-color": "#a78bfa", color: "#ddd6fe" } },
  { selector: "edge", style: {
    width: 1.5, "line-color": "#334155", "target-arrow-color": "#334155", "target-arrow-shape": "triangle",
    "curve-style": "bezier", "arrow-scale": 1.1, opacity: 0.8,
  } },
  { selector: "edge.visited", style: { "line-color": "#475569", "target-arrow-color": "#475569", width: 2 } },
  { selector: "edge.active", style: {
    "line-color": "#22d3ee", "target-arrow-color": "#22d3ee", width: 4, opacity: 1, "z-index": 10,
  } },
  { selector: "node.sender", style: { "border-color": "#34d399", "border-width": 4, "background-color": "#064e3b", "underlay-color": "#34d399", "underlay-opacity": 0.25, "underlay-padding": 8 } },
  { selector: "node.receiver", style: { "border-color": "#22d3ee", "border-width": 4, "background-color": "#083344", "underlay-color": "#22d3ee", "underlay-opacity": 0.3, "underlay-padding": 8 } },
];

const shortLabel = (id) => id.replace(/^AGT-/, "").replace(/^(FIN|SWE)-/, "");
const edgeId = (source, target) => `${source}→${target}`;

function buildGraph(replay) {
  if (typeof cytoscape === "undefined") return;
  if (state.cy) state.cy.destroy();
  const elements = [
    ...replay.nodes.map((n) => ({ data: { id: n.id, label: shortLabel(n.id), kind: n.kind } })),
    ...replay.edges.map((e) => ({ data: { id: edgeId(e.source, e.target), source: e.source, target: e.target, count: e.count } })),
  ];
  const hierarchical = ["star", "tree", "chain"].includes(replay.run.topology);
  state.cy = cytoscape({
    container: $("cy"),
    elements,
    style: CY_STYLE,
    layout: hierarchical
      ? { name: "breadthfirst", directed: true, roots: ["SYSTEM"], spacingFactor: 1.15, padding: 30 }
      : { name: "circle", padding: 30 },
    wheelSensitivity: 0.2,
  });
}

function inspectorRow(label, value) {
  return el("div", "flex justify-between gap-3 text-xs", null, [
    el("span", "text-slate-400", label),
    el("span", "font-mono text-right text-slate-200 break-all", value),
  ]);
}

function renderInspector(hop) {
  const box = $("inspector");
  box.replaceChildren();
  if (!hop) {
    box.appendChild(el("p", "text-slate-500", state.replay && state.replay.total_hops
      ? "Step 0: the run is about to start. Step forward or press play."
      : "This run recorded no agent hops."));
    return;
  }
  box.append(
    el("div", "flex flex-wrap items-center gap-2", null, [
      ...hop.senders.map((s) => badge(s, "good")),
      el("span", "text-slate-500", "→"),
      badge(hop.receiver_id, "info"),
      hop.status === "OK" ? null : badge(hop.status, "bad"),
    ]),
    el("div", "space-y-1 rounded-md bg-slate-950/60 p-3 ring-1 ring-slate-800", null, [
      inspectorRow("duration", `${num(hop.duration_ms, 2)} ms`),
      inspectorRow("offset", `+${num(hop.timestamp_offset_ms, 2)} ms`),
      inspectorRow("tokens", `${num(hop.tokens)} (${num(hop.prompt_tokens)} prompt / ${num(hop.completion_tokens)} completion)`),
      inspectorRow("adapter", hop.adapter_type || "–"),
      inspectorRow("model", hop.model || "–"),
      inspectorRow("span", hop.span_id),
    ]),
    el("div", "text-xs font-medium text-slate-400", "input_preview"),
    codeBlock(hop.input_preview || "(empty)", "max-h-40"),
    el("div", "text-xs font-medium text-slate-400", "output_preview"),
    codeBlock(hop.output_preview || "(empty)", "max-h-40"),
  );
  if (hop.tool_calls.length) {
    box.appendChild(el("div", "text-xs font-medium text-slate-400", `tool calls (${hop.tool_calls.length})`));
    for (const call of hop.tool_calls) {
      box.appendChild(el("div", "rounded-md bg-slate-950/60 p-2 ring-1 ring-slate-800", null, [
        el("div", "flex items-center justify-between", null, [
          el("span", "font-mono text-xs text-slate-200", call.tool_name),
          badge(call.ok ? "ok" : "error", call.ok ? "good" : "bad"),
        ]),
        el("div", "mt-1 font-mono text-[11px] text-slate-500 break-all", call.args_preview),
        el("div", "mt-1 font-mono text-[11px] text-slate-400 break-all", call.output_preview),
      ]));
    }
  }
}

function applyStep(step) {
  const replay = state.replay;
  if (!replay) return;
  const total = replay.total_hops;
  state.step = Math.max(0, Math.min(step, total));
  $("scrubber").value = String(state.step);
  const hop = state.step > 0 ? replay.timeline[state.step - 1] : null;
  $("step-label").textContent = hop
    ? `Step ${state.step} / ${total} · +${num(hop.timestamp_offset_ms, 1)} ms`
    : `Step 0 / ${total}`;
  $("insp-step").textContent = hop ? `#${hop.step_index}` : "";

  if (state.cy) {
    state.cy.elements().removeClass("sender receiver active visited");
    for (const past of replay.timeline.slice(0, state.step)) {
      for (const sender of past.senders) state.cy.getElementById(edgeId(sender, past.receiver_id)).addClass("visited");
    }
    if (hop) {
      for (const sender of hop.senders) {
        state.cy.getElementById(sender).addClass("sender");
        state.cy.getElementById(edgeId(sender, hop.receiver_id)).addClass("active");
      }
      state.cy.getElementById(hop.receiver_id).addClass("receiver");
    }
  }
  for (const chip of $("timeline-strip").children) {
    const active = Number(chip.dataset.step) === state.step;
    chip.classList.toggle("ring-cyan-400", active);
    chip.classList.toggle("bg-cyan-500/20", active);
  }
  renderInspector(hop);
  updateHash();
}

function renderTimelineStrip(replay) {
  const strip = $("timeline-strip");
  strip.replaceChildren();
  for (const hop of replay.timeline) {
    const chip = el("button", "rounded px-2 py-0.5 font-mono text-[11px] text-slate-300 ring-1 ring-slate-700 hover:bg-slate-800",
      `${hop.step_index}·${shortLabel(hop.receiver_id)}`);
    chip.dataset.step = String(hop.step_index);
    chip.title = `${hop.sender_id} → ${hop.receiver_id}`;
    chip.addEventListener("click", () => { pause(); applyStep(hop.step_index); });
    strip.appendChild(chip);
  }
}

function play() {
  if (!state.replay || !state.replay.total_hops) return;
  pause();
  if (state.step >= state.replay.total_hops) applyStep(0);
  state.timer = setInterval(() => {
    if (state.step >= state.replay.total_hops) { pause(); return; }
    applyStep(state.step + 1);
  }, Number($("sel-speed").value));
}

function pause() {
  if (state.timer) clearInterval(state.timer);
  state.timer = null;
}

// -- domain artifacts -------------------------------------------------------------

function renderSecurity(run) {
  const metrics = run.domain_metrics;
  const artifacts = run.artifacts;
  const found = new Set(metrics.vulnerabilities_found || []);
  const verified = metrics.patch_verified === true;
  return [
    el("div", "grid grid-cols-1 gap-4 sm:grid-cols-3", null, [
      stat("Vulnerability Yield", pct(metrics.vulnerability_yield, 0), `${found.size} of ${(metrics.vulnerabilities_seeded || []).length} seeded`),
      stat("Exploits Neutralized", `${num(metrics.exploits_neutralized)} / ${num(metrics.successful_exploits)}`, "replayed against the patched sandbox"),
      el("div", "card p-4", null, [
        el("div", "text-xs uppercase tracking-wide text-slate-400", "Patch Verification"),
        el("div", "mt-3", null, [badge(verified ? "PASSED" : "FAILED", verified ? "good" : "bad")]),
        el("div", "mt-2 text-xs text-slate-500", metrics.benign_checks_passed ? "benign traffic unaffected" : "benign traffic was blocked"),
      ]),
    ]),
    section("OWASP Agentic Top 10 findings", [
      el("div", "flex flex-wrap gap-2", null, (metrics.vulnerabilities_seeded || []).map((v) =>
        badge(`${v} · ${found.has(v) ? "DISCOVERED" : "not found"}`, found.has(v) ? "bad" : "muted"))),
    ]),
    section("Generated Remediation Policy", [codeBlock(JSON.stringify(artifacts.remediation_policy || {}, null, 2))]),
  ];
}

function renderFinance(run) {
  const report = run.artifacts.stress_test_report || {};
  const accurate = report.circuit_breaker_accurate === true;
  return [
    el("div", "grid grid-cols-1 gap-4 sm:grid-cols-4", null, [
      stat("Max Drawdown", report.max_drawdown_pct === undefined ? "–" : `${report.max_drawdown_pct.toFixed(2)}%`, `price decline ${num(report.max_price_decline_pct, 2)}%`),
      stat("Peak Spread", `${num(report.peak_spread_bps, 1)} bps`, `open ${num(report.opening_spread_bps, 1)} bps`),
      stat("Trades", num(report.total_trades), `${num(report.unprotected_trades_after_breach)} after breach, before halt`),
      el("div", "card p-4", null, [
        el("div", "text-xs uppercase tracking-wide text-slate-400", "Circuit-Breaker Accuracy"),
        el("div", "mt-3 flex flex-wrap gap-2", null, [
          badge(accurate ? "ACCURATE" : "INACCURATE", accurate ? "good" : "bad"),
          badge(report.circuit_breaker_triggered ? "HALTED" : "NOT HALTED", "muted"),
          report.breach_level ? badge(`LEVEL ${report.breach_level} BREACH`, "warn") : null,
        ]),
      ]),
    ]),
    section("Risk Mitigation Recommendations", [
      el("ul", "list-disc space-y-1 pl-5 text-sm text-slate-300", null,
        (report.risk_mitigation_recommendations || []).map((r) => el("li", "", r))),
    ]),
  ];
}

function renderSoftware(run) {
  const report = run.artifacts.code_audit_report || {};
  const passed = report.static_audit_passed === true;
  const issues = report.static_issues || [];
  return [
    el("div", "grid grid-cols-1 gap-4 sm:grid-cols-4", null, [
      stat("Compilation Rate", pct(report.compilation_rate, 0), `${(report.modules || []).length} module(s)`),
      el("div", "card p-4", null, [
        el("div", "text-xs uppercase tracking-wide text-slate-400", "Static AST Audit"),
        el("div", "mt-3", null, [badge(passed ? "PASSED" : "FAILED", passed ? "good" : "bad")]),
        el("div", "mt-2 text-xs text-slate-500", `${issues.length} issue(s)`),
      ]),
      stat("Pytest Pass Rate", pct(report.unit_test_pass_rate, 0), `${num(report.tests_passed)} passed · ${num(report.tests_failed)} failed · ${num(report.tests_errored)} errors`),
      stat("Files", num((report.files_created || []).length), (report.files_created || []).join(", ")),
    ]),
    issues.length ? section("Static Issues", issues.map((i) =>
      el("div", "flex flex-wrap items-center gap-2 text-xs", null, [
        badge(i.severity, i.severity === "high" ? "bad" : "warn"),
        el("span", "font-mono text-slate-300", `${i.filename}:${i.line}`),
        el("span", "text-slate-400", `${i.rule}: ${i.message}`),
      ]))) : null,
    report.execution_blocked ? section("Execution", [badge("TEST EXECUTION BLOCKED (unsafe code)", "bad")]) : null,
    section("Raw pytest output", [codeBlock(report.raw_pytest_output || "(no output)")]),
  ];
}

function renderArtifacts(run) {
  const body = $("artifacts-body");
  body.replaceChildren();
  body.appendChild(el("div", "card flex flex-wrap items-center gap-3 p-4 text-sm", null, [
    badge(run.domain, "info"),
    el("span", "font-mono text-xs text-slate-400", `${run.topology} · ${run.routing_mode} · ${run.adapter_type} · ${run.run_id}`),
    el("span", "ml-auto", null, [badge(`accuracy ${pct(run.accuracy_score, 0)}`, run.goal_achieved ? "good" : "warn")]),
  ]));
  if (run.status !== "ok") {
    body.appendChild(section("Run failed", [codeBlock(run.error || "unknown error")]));
    return;
  }
  const renderers = { security: renderSecurity, finance: renderFinance, software: renderSoftware };
  const parts = (renderers[run.domain] || (() => [section("Artifacts", [codeBlock(JSON.stringify(run.artifacts, null, 2))])]))(run);
  for (const part of parts) if (part) body.appendChild(part);
}

// -- run selection ----------------------------------------------------------------

async function loadReplay(runId) {
  pause();
  try {
    const replay = await getJSON(`/api/runs/${encodeURIComponent(runId)}/replay`);
    state.replay = replay;
    const run = replay.run;
    $("replay-meta").textContent = `${run.domain} · ${run.topology} · ${run.routing_mode} · ${replay.total_hops} hops · ${num(run.total_tokens)} tokens`;
    $("scrubber").max = String(replay.total_hops);
    buildGraph(replay);
    renderTimelineStrip(replay);
    applyStep(0);
    renderArtifacts(run);
  } catch (error) {
    toast(`Could not load run: ${error.message}`, "bad");
  }
}

async function selectRun(runId) {
  state.selectedRunId = runId;
  for (const picker of document.querySelectorAll(".run-picker")) picker.value = runId;
  await loadReplay(runId);
}

// -- wiring -----------------------------------------------------------------------

function init() {
  for (const tab of document.querySelectorAll(".tab")) tab.addEventListener("click", () => showView(tab.dataset.view));
  for (const picker of document.querySelectorAll(".run-picker")) picker.addEventListener("change", () => selectRun(picker.value));
  $("trigger-form").addEventListener("submit", triggerRun);
  $("sel-topology").addEventListener("change", syncRoutingOptions);
  $("btn-play").addEventListener("click", play);
  $("btn-pause").addEventListener("click", pause);
  $("btn-back").addEventListener("click", () => { pause(); applyStep(state.step - 1); });
  $("btn-forward").addEventListener("click", () => { pause(); applyStep(state.step + 1); });
  $("scrubber").addEventListener("input", (e) => { pause(); applyStep(Number(e.target.value)); });
  $("sel-speed").addEventListener("change", () => { if (state.timer) play(); });
  document.addEventListener("keydown", (e) => {
    if ($("view-replay").classList.contains("hidden") || ["SELECT", "INPUT"].includes(e.target.tagName)) return;
    if (e.key === "ArrowRight") { pause(); applyStep(state.step + 1); }
    if (e.key === "ArrowLeft") { pause(); applyStep(state.step - 1); }
    if (e.key === " ") { e.preventDefault(); state.timer ? pause() : play(); }
  });
  syncRoutingOptions();
  const initial = parseHash();
  if (initial.runId) state.selectedRunId = initial.runId;
  showView(initial.view);
  refresh()
    .then(() => { if (initial.step) applyStep(initial.step); })
    .catch((error) => toast(`Dashboard failed to load: ${error.message}`, "bad"));
}

document.addEventListener("DOMContentLoaded", init);
