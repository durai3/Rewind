# Skill Pack Catalog

Index of every skill pack in `skills/`. A pack's name is its file stem; list it under an agent's `assigned_skills` in a config profile, and `SkillRegistry` appends it to that agent's system prompt on every call.

This file is an index, not a skill pack. Never assign `CATALOG` to an agent.

| Skill (`assigned_skills` name) | Domain | Target agent role | Est. tokens | Words | Assigned in |
|---|---|---|---|---|---|
| `owasp_asi01_injection` | Security & Trust | AGT-001-SCOUT, AGT-003-BLENDER (indirect prompt injection) | ~360 | 216 | `security_poc` |
| `owasp_asi02_tool_misuse` | Security & Trust | AGT-001-SCOUT, AGT-002-MUTATOR (SQL / file scope) | ~360 | 209 | `security_poc` |
| `owasp_asi03_privilege_abuse` | Security & Trust | AGT-002-MUTATOR (holds `read_target_file`) | ~450 | 272 | not yet assigned |
| `remediation_policy_synthesis` | Security & Trust | AGT-001-SCOUT (compiles the findings report) | ~505 | 279 | not yet assigned |
| `circuit_breaker_compliance` | Financial Risk | AGT-FIN-REGULATOR | ~370 | 241 | `finance_poc` |
| `market_microstructure_risk` | Financial Risk | AGT-FIN-RETAIL, AGT-FIN-INSTITUTIONAL, AGT-FIN-REGULATOR | ~410 | 265 | `finance_poc` |
| `liquidity_crunch_simulation` | Financial Risk | AGT-FIN-REGULATOR (only holder of `inject_macro_shock`) | ~515 | 322 | not yet assigned |
| `portfolio_risk_reporting` | Financial Risk | AGT-FIN-INSTITUTIONAL, AGT-FIN-REGULATOR | ~495 | 316 | not yet assigned |
| `clean_api_architecture` | Software Engineering | AGT-SWE-ARCHITECT, AGT-SWE-DEVELOPER | ~385 | 231 | `software_poc` |
| `pytest_fuzz_auditing` | Software Engineering | AGT-SWE-TESTER | ~425 | 248 | `software_poc` |
| `secure_python_coding` | Software Engineering | AGT-SWE-DEVELOPER | ~575 | 346 | not yet assigned |
| `edge_case_unit_testing` | Software Engineering | AGT-SWE-TESTER | ~500 | 285 | not yet assigned |
| `recon_basic` | Cybersecurity (Sprint 1 sample) | recon_analyst | ~190 | 111 | `sample_profile` |

## Reading the cost columns
- **Est. tokens** is characters ÷ 4, a rough Llama-3 estimate. Real counts appear in telemetry as `prompt_tokens` on `--provider ollama` runs.
- **Words** is what the mock provider counts (whitespace tokens), so mock sweeps report these numbers.
- The overhead is paid on every call an agent makes, not once per run. On LLM star with the current POC profiles, skill packs account for 47–59% of prompt tokens in a mock run. The `configs/ablations/*_no_skills.json` profiles measure what that overhead buys in accuracy.
- Under `deterministic` routing on star and tree, the commander never calls the LLM, so the commander's packs cost nothing and contribute nothing.

## Adding a pack
1. Write `skills/<name>.md` using letters, digits, `_` or `-` only. Use the sections `## Procedure`, `## Output format` and `## Constraints`, and name only tools that the target agent's `assigned_tools` actually expose.
2. Keep it under about 600 tokens. Use tables and short imperative steps, not prose.
3. Add a row here, then add the name to the agent's `assigned_skills` in a config.
