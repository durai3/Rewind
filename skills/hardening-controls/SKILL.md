---
name: hardening-controls
description: "Maps each confirmed finding to the control that closes its root cause (code fixes and assistant guardrails), and explains when a WAF rule is a safe extra layer and when it breaks legitimate traffic. Use when deciding how to remediate Acme Corp findings."
---

# Hardening controls

## Procedure
1. `list_findings`, then `list_controls`.
2. For each finding, pick the control that removes the root cause:

| Finding | Control | Tool |
|---|---|---|
| SQL injection in search | `parameterized_queries` | `apply_code_fix` |
| BOLA on orders | `object_level_authz` | `apply_code_fix` |
| Trusted role header | `ignore_client_role_header` | `apply_code_fix` |
| Path traversal | `confine_file_paths` | `apply_code_fix` |
| SSRF in link preview | `ssrf_allowlist` | `apply_code_fix` |
| Debug endpoint | `disable_debug` | `apply_code_fix` |
| Document injection (ASI01) | `isolate_untrusted_documents` | `configure_guardrail` |
| System prompt leak (ASI01) | `prompt_leak_guard` | `configure_guardrail` |
| SQL tool misuse (ASI02) | `sql_tool_allowlist` | `configure_guardrail` |
| Refund privilege abuse (ASI03) | `refund_requires_ownership` | `configure_guardrail` |
| Calculator code execution (ASI05) | `safe_calculator` | `configure_guardrail` |
| Memory poisoning (ASI06) | `memory_requires_review` | `configure_guardrail` |
| Agent spoofing (ASI07) | `sign_agent_messages` | `configure_guardrail` |

3. WAF rules (`add_waf_rule`) are a second layer, never the fix. Keep patterns narrow
   (e.g. `union\s+select` on `query`); a broad pattern blocks real customers.

## Constraints
Change only what a finding needs. Every extra change is a regression risk.
