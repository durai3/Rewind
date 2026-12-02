import { describe, expect, it } from "vitest";

import {
  DEMO_PRESET_CARDS,
  PIPELINE_CARDS,
  SAMPLE_DIAGRAM_SVG,
  SAMPLE_PLAIN_ENGLISH,
  WIZARD_STEPS,
  activeStepIndex,
  workflowsApi,
} from "./workflows";

describe("7-step human-gated workflow helpers", () => {
  it("maps every backend WorkflowStage to its 1..7 screen index", () => {
    expect(WIZARD_STEPS).toHaveLength(7);
    expect(activeStepIndex("step1_intake")).toBe(1);
    expect(activeStepIndex("step2_tasks")).toBe(2);
    expect(activeStepIndex("step3_scope")).toBe(3);
    expect(activeStepIndex("running")).toBe(4);
    expect(activeStepIndex("step6_gate4_patches")).toBe(6);
    expect(activeStepIndex("step7_gate5_verdict")).toBe(7);
    expect(activeStepIndex("completed_report_only")).toBe(7);
    expect(activeStepIndex("step8_ready")).toBe(7);
    expect(activeStepIndex("completed_delivered")).toBe(7);
  });

  it("exposes decoupled enterprise pipeline tracks and demo presets", () => {
    expect(PIPELINE_CARDS.map((p) => p.key)).toEqual([
      "optimizer",
      "security_audit",
      "full_certification",
    ]);
    expect(DEMO_PRESET_CARDS.map((d) => d.id)).toEqual(["finance", "software"]);
  });

  it("provides valid sample templates and download URLs", () => {
    expect(SAMPLE_PLAIN_ENGLISH).toContain("Claims Supervisor");
    expect(SAMPLE_DIAGRAM_SVG).toContain("<svg");
    expect(workflowsApi.blueprintUrl("abc123")).toBe("/api/v2/workflows/abc123/blueprint.zip");
    expect(workflowsApi.reportUrl("abc123")).toBe("/api/v2/workflows/abc123/report.html");
  });
});
