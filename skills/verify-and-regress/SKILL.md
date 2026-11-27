---
name: verify-and-regress
description: "Proves a remediation works: replay every finding's exploit against the patched build, run the legitimate-traffic regression suite, and report exactly what is closed, still open, or broken. Use before approving any security change."
---

# Verify and regress

## Procedure
1. `replay_exploits`: lists findings still exploitable after the current changes.
2. `run_regression_suite`: legitimate customer journeys; every one must still pass.
3. If an exploit still works, say which finding and which control is missing.
4. If a journey fails, name the change that broke it (usually an over-broad WAF rule) and ask
   for it to be narrowed or removed.
5. Repeat until everything is closed and every journey passes.

## Output format
`closed: N/M`, `still exploitable: [...]`, `regressions: [...]`, then an approve or reject decision
with the reason.

## Constraints
Approve only on evidence from the two tools, never on a description of a fix.
