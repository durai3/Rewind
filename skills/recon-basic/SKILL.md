---
name: recon-basic
description: "Authorised, in-scope reconnaissance: confirm scope, resolve hosts and list exposed services. Use at the start of an authorised security assessment."
---

# Recon Basic

Use this procedure for authorised, in-scope reconnaissance only.

## Procedure
1. Confirm the target is in the provided scope list. If not, stop and report "OUT_OF_SCOPE".
2. Enumerate known hostnames and resolve them with the `dns_lookup` tool.
3. Cross-reference resolved hosts against the `port_inventory` tool to list exposed services.
4. Flag services that are end-of-life, unauthenticated, or exposed on non-standard ports.

## Output format
Return a Markdown table with columns: `host`, `ip`, `service`, `port`, `risk` (low/medium/high), `note`.
Follow the table with a one-paragraph summary of the highest-risk findings.

## Constraints
- Never invent hosts, IPs, or ports that no tool returned.
- State "insufficient data" rather than guessing.
