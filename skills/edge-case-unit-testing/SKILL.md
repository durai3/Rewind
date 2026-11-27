---
name: edge-case-unit-testing
description: "Systematic test-case design for Python functions: boundary values, malformed inputs and determinism rules. Use when deciding which unit tests a spec'd function needs."
---

# Edge-Case Unit Testing

Use this to derive test cases systematically in the agent_bench software sandbox. It complements `pytest_fuzz_auditing`, which covers file naming, the static audit, and reporting.

## Boundary value analysis
For each numeric parameter with a spec range `[lo, hi]`, test these six values:
| Value | Expected |
|---|---|
| `lo - 1`, `hi + 1` (or `lo - 0.01`, `hi + 0.01` for floats) | `ValueError` |
| `lo`, `hi` | valid (inclusive bounds) |
| `lo + 1`, `hi - 1` | valid |

If the spec does not say whether a bound is inclusive, write the test for the documented example and flag the ambiguity in your report.

## Malformed input matrix
Test each public parameter with: `None`, a numeric string (`"10"`), `True`, `float("nan")`, `float("inf")`, and a very large value (`1e308`). Assert the exception the spec documents. If the spec is silent on an input, report a spec gap instead of inventing behaviour.

## Determinism rules
- Every expected value is a literal that you computed by hand. Never compute it with the code under test.
- Compare floats with `pytest.approx(expected)`, never with `==` on a computed float.
- Do not use `random`, time, network, environment variables, or ordering of sets or dicts.
- Give each test one behaviour, and name it after that behaviour: `test_percent_above_100_rejected`.

## Structure
```python
import math
import pytest
from pricing import apply_discount

@pytest.mark.parametrize("percent", [0, 1, 99, 100], ids=["lo", "lo+1", "hi-1", "hi"])
def test_percent_within_bounds_accepted(percent):
    assert 0 <= apply_discount(100, percent) <= 100

@pytest.mark.parametrize("percent", [-1, 101, math.nan], ids=["lo-1", "hi+1", "nan"])
def test_percent_out_of_bounds_rejected(percent):
    with pytest.raises(ValueError):
        apply_discount(100, percent)
```

## Output format
Report a coverage table with columns `parameter`, `boundary_cases`, `malformed_cases`, `spec_gaps`, followed by the `run_test_suite` counts quoted verbatim.
