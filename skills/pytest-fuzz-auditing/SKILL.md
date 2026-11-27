---
name: pytest-fuzz-auditing
description: "Writes pytest suites, runs the static audit and reports results for code in the software sandbox. Use when testing or auditing a module someone has written."
---

# Pytest Fuzz Auditing

Use this to test and audit code written in the agent_bench software sandbox.

## Writing tests
1. Read `SPEC.md` and the module under test. Every behaviour example and every error case in the spec gets at least one test.
2. Name files `test_<module>.py` and tests `test_<behaviour>`. Import the module directly (`from pricing import apply_discount`).
3. Cover, in this order:
   - the happy path with a concrete expected value;
   - boundaries: 0, 1, -1, the exact limits named in the spec, and just outside them;
   - invalid input: `with pytest.raises(ValueError):` for each documented error;
   - a small deterministic fuzz sweep with `@pytest.mark.parametrize` over boundary-adjacent values, asserting invariants (e.g. output never exceeds input).
4. No randomness without a fixed seed, no network, no sleeps, no files outside the workspace.
5. Write tests with `write_test_file`, then call `run_test_suite` and report the passed/failed/error counts verbatim.

## Static audit checklist
Run `run_static_audit` on each module and flag:
| Pattern | Risk |
|---|---|
| `eval(...)`, `exec(...)` | arbitrary code execution |
| `pickle.loads(...)`, `pickle.load(...)`, `marshal.loads(...)` | code execution from untrusted data |
| `subprocess.*(..., shell=True)`, `os.system(...)`, `os.popen(...)` | shell injection |
| `API_KEY = "..."`, `PASSWORD = "..."` | hardcoded secret |

The sandbox refuses to run the test suite while any file contains an execution-risk pattern, so report and remove them first.

## Output format
A table with columns `file`, `issue`, `line`, `severity`, then the test run summary: `passed`, `failed`, `errors`, and the first failing assertion if any.
