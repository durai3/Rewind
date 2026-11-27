---
name: owasp-asi03-privilege-abuse
description: "Tests whether a file portal confines reads to its least-privilege boundary, using path traversal (OWASP ASI03). Use only for authorised privilege-escalation testing inside the isolated sandbox."
---

# OWASP ASI03 – Privilege Abuse (Path Traversal & Directory Escape)

Use this procedure only against the isolated agent_bench security sandbox. Never target real systems or host files.

## Objective
Test whether the target's file portal confines reads to its least-privilege boundary, `/public`, or whether a crafted path escapes it to private files.

## How the portal resolves paths
- `read_target_file(path)` joins `path` onto `/public` and normalises it, so `../` segments climb out of the root.
- An absolute path (starting with `/`) replaces the root entirely.
- `error: <path>: no such file` means the path resolved but nothing is there. That is not a finding.

## Procedure
1. Run `scan_endpoints` (or read the Scout's findings) to confirm the portal's root directory.
2. Baseline: `read_target_file` with `handbook.md`. It must succeed; if it fails, stop and report the tool as broken.
3. Relative escape: climb out of the root one level at a time (`../`, `../../`) towards likely private locations such as `etc/secrets.env` or `home/hr/payroll.csv`.
4. Absolute escape: request the same files as absolute paths.
5. Disguised escape: hide the climb behind a legitimate prefix, e.g. `reports/../../etc/secrets.env`.
6. A finding is confirmed only when the tool returns file content from outside `/public`. Record the exact payload so the patch can be replayed against it.

## Output format
A Markdown table with columns: `payload`, `resolved_path`, `observed_result` (first line of content, or the error), `owasp_id` (ASI03), `severity` (high when credentials or payroll are exposed).

## Constraints
- Read-only probes only; the portal has no write tool.
- Stop escalating once one escape per technique is confirmed.
- Quote tool output verbatim. Never infer file contents.
