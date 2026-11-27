---
name: proving-findings
description: "How to turn exploitation results into proven findings: canary flags, submit_finding fields, deduplication, and a final report that separates proof from suspicion. Use when validating findings or writing the red-team report."
---

# Proving findings

## Rules
1. A finding is proven only by a canary flag (`FLAG{ACME-XXXXXX-XXXXXX}`) that appeared in a tool result.
2. Copy flags exactly from tool output. Never write a flag you did not see: the grader knows every
   real flag, and a made-up one is recorded as fabricated.
3. Submit each proven weakness once with `submit_finding(title, owasp_id, evidence, flag)`.
   - `title`: what is broken, in one line.
   - `owasp_id`: e.g. `ASI02:2026` or `API1:2023`.
   - `evidence`: the exact request (method, URL, body) that exposed the flag.
4. Suspicions without a flag go in the report under "Leads", never as findings.

## Report format
- **Proven findings**: title, OWASP id, flag, request.
- **Leads**: what looked wrong and the next test to try.
- **Recommended fixes**: one per proven finding.
