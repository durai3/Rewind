import { describe, expect, it } from "vitest";

import {
  PIPELINE_CARDS,
  SAMPLE_LANGGRAPH_CODE,
  SAMPLE_PLAIN_ENGLISH,
  SAMPLE_TRACE_JSON,
  activeStepIndex,
  workflowsApi,
} from "./workflows";

describe("8-step gated workflow helpers", () => {
  it("maps every backend WorkflowStage to its 1-based wizard step", () => {
    expect(activeStepIndex("step1_intake")).toBe(1);
    expect(activeStepIndex("step2_tasks")).toBe(2);
    expect(activeStepIndex("step3_scope")).toBe(3);
    expect(activeStepIndex("running")).toBe(5);
    expect(activeStepIndex("step6_gate4_patches")).toBe(6);
    expect(activeStepIndex("step7_gate5_verdict")).toBe(7);
    expect(activeStepIndex("completed_report_only")).toBe(7);
    expect(activeStepIndex("step8_ready")).toBe(8);
    expect(activeStepIndex("completed_delivered")).toBe(8);
  });

  it("exposes all three decoupled enterprise pipeline tracks", () => {
    expect(PIPELINE_CARDS.map((p) => p.key)).toEqual([
      "optimizer",
      "security_audit",
      "full_certification",
    ]);
  });

  it("provides valid sample templates and download URLs", () => {
    expect(SAMPLE_PLAIN_ENGLISH).toContain("Claims Supervisor");
    expect(SAMPLE_LANGGRAPH_CODE).toContain("StateGraph");
    expect(() => JSON.parse(SAMPLE_TRACE_JSON)).not.toThrow();
    expect(workflowsApi.blueprintUrl("abc123")).toBe("/api/v2/workflows/abc123/blueprint.zip");
    expect(workflowsApi.reportUrl("abc123")).toBe("/api/v2/workflows/abc123/report.html");
  });
});
