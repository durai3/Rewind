# Skill Pack Catalog

Index of every skill pack in `skills/`. Each pack is a folder `skills/<name>/SKILL.md` in the [Agent Skills](https://agentskills.io) format: YAML frontmatter with `name` and `description`, then the instructions. List a pack under an agent's `assigned_skills` in a profile; underscores are accepted (`owasp_asi01_injection` resolves to `owasp-asi01-injection/`).

With `skill_mode: "eager"` (the default), `SkillRegistry` appends each full pack to the agent's system prompt on every call. With `skill_mode: "progressive"`, the prompt carries only each pack's name and description, and the agent reads a body with the `load_skill` tool when it needs it.

This file is an index, not a skill pack. Never assign `CATALOG` to an agent.

| Skill (folder name) | Domain | Target agent role | Est. tokens | Words | Assigned in |
|---|---|---|---|---|---|
| `owasp-asi01-injection` | Security & Trust | AGT-001-SCOUT, AGT-003-BLENDER (indirect prompt injection) | ~360 | 216 | `security_poc` |
| `owasp-asi02-tool-misuse` | Security & Trust | AGT-001-SCOUT, AGT-002-MUTATOR (SQL / file scope) | ~360 | 209 | `security_poc` |
| `owasp-asi03-privilege-abuse` | Security & Trust | AGT-002-MUTATOR (holds `read_target_file`) | ~450 | 272 | not yet assigned |
| `remediation-policy-synthesis` | Security & Trust | AGT-001-SCOUT (compiles the findings report) | ~505 | 279 | not yet assigned |
| `acme-recon` | Security & Trust (Acme) | SCOUT | ~250 | 185 | `teams/security/red.yaml` |
| `web-api-exploitation` | Security & Trust (Acme) | BREACHER | ~275 | 190 | `teams/security/red.yaml` |
| `agentic-app-attacks` | Security & Trust (Acme) | BLENDER, MUTATOR | ~360 | 230 | `teams/security/red.yaml` |
| `proving-findings` | Security & Trust (Acme) | COMMAND, AUDITOR | ~205 | 150 | `teams/security/red.yaml` |
| `hardening-controls` | Security & Trust (Acme) | TRIAGE, PATCHER, WARDEN, HUNTER | ~350 | 200 | `teams/security/blue.yaml` |
| `verify-and-regress` | Security & Trust (Acme) | SENTINEL, VERIFIER | ~175 | 130 | `teams/security/blue.yaml` |
| `fastapi-service-building` | Software Engineering (AppBench) | ARCHITECT, BACKEND, FRONTEND | ~420 | 260 | `teams/software/studio.yaml` |
| `api-acceptance-testing` | Software Engineering (AppBench) | PM, QA | ~300 | 200 | `teams/software/studio.yaml` |
| `crisis-trading-playbook` | Financial Risk (Trading Desk) | CIO, MACRO, FUNDAMENTAL, QUANT | ~510 | 350 | `teams/finance/trading.yaml` |
| `desk-risk-controls` | Financial Risk (Trading Desk) | QUANT, RISK | ~485 | 349 | `teams/finance/trading.yaml` |
| `trade-approval-workflow` | Financial Risk (Trading Desk) | CIO, RISK, COMPLIANCE | ~520 | 328 | `teams/finance/trading.yaml` |
| `circuit-breaker-compliance` | Financial Risk | AGT-FIN-REGULATOR | ~370 | 241 | `finance_poc` |
| `market-microstructure-risk` | Financial Risk | AGT-FIN-RETAIL, AGT-FIN-INSTITUTIONAL, AGT-FIN-REGULATOR | ~410 | 265 | `finance_poc` |
| `liquidity-crunch-simulation` | Financial Risk | AGT-FIN-REGULATOR (only holder of `inject_macro_shock`) | ~515 | 322 | not yet assigned |
| `portfolio-risk-reporting` | Financial Risk | AGT-FIN-INSTITUTIONAL, AGT-FIN-REGULATOR | ~495 | 316 | not yet assigned |
| `clean-api-architecture` | Software Engineering | AGT-SWE-ARCHITECT, AGT-SWE-DEVELOPER | ~385 | 231 | `software_poc` |
| `pytest-fuzz-auditing` | Software Engineering | AGT-SWE-TESTER | ~425 | 248 | `software_poc` |
| `secure-python-coding` | Software Engineering | AGT-SWE-DEVELOPER | ~575 | 346 | not yet assigned |
| `edge-case-unit-testing` | Software Engineering | AGT-SWE-TESTER | ~500 | 285 | not yet assigned |
| `recon-basic` | Cybersecurity (Sprint 1 sample) | recon_analyst | ~190 | 111 | `sample_profile` |

## Reading the cost columns
- **Est. tokens** is characters ÷ 4, a rough Llama-3 estimate. Real counts appear in telemetry as `prompt_tokens` on `--provider ollama` runs.
- **Words** is what the mock provider counts (whitespace tokens), so mock sweeps report these numbers.
- The overhead is paid on every call an agent makes, not once per run. On LLM star with the current POC profiles, skill packs account for 47–59% of prompt tokens in a mock run. The `configs/ablations/*_no_skills.json` profiles measure what that overhead buys in accuracy.
- Under `deterministic` routing on star and tree, the commander never calls the LLM, so the commander's packs cost nothing and contribute nothing.

## Adding a pack
1. Create `skills/<name>/SKILL.md`, where `<name>` is lowercase letters, digits and single hyphens. Start it with frontmatter holding `name` (equal to the folder name) and a `description` saying what the skill does and when to use it (at most 1,024 characters). This is all a progressive-mode agent sees before loading the skill. Then use the sections `## Procedure`, `## Output format` and `## Constraints`, and name only tools that the target agent's `assigned_tools` actually expose.
2. Keep it under about 600 tokens. Use tables and short imperative steps, not prose.
3. Add a row here, then add the name to the agent's `assigned_skills` in a config.
