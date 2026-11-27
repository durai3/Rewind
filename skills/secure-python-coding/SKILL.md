---
name: secure-python-coding
description: "Lists banned code-execution sinks and their safe replacements, as enforced by run_static_audit. Use whenever writing Python modules in the software sandbox."
---

# Secure Python Coding

Use this when writing modules in the agent_bench software sandbox. `run_static_audit` enforces the banned list below, and the test suite will not run while any execution risk is present.

## Banned (audit failures)
| Never write | Use instead |
|---|---|
| `eval(...)`, `exec(...)` | Explicit parsing, e.g. `int(s)` or `ast.literal_eval` for literals |
| `pickle.load(s)`, `marshal.loads` | `json.loads` |
| `os.system`, `os.popen`, `subprocess.*(..., shell=True)` | Pure Python; shell access is never needed here |
| `API_KEY = "..."`, `PASSWORD = "..."` | `os.environ.get("API_KEY")`, or no secret at all |

## Input validation at the public boundary
1. Check types first: `if not isinstance(x, (int, float)) or isinstance(x, bool): raise TypeError(...)`. `bool` is a subclass of `int`.
2. Reject `NaN` and infinity with `math.isfinite(x)` before any range check, because `NaN < 0` is `False`.
3. Check ranges with inclusive bounds exactly as the spec states, and raise `ValueError` with a message naming the parameter and the allowed range.
4. Validate once at the public function. Private helpers may then trust their inputs.

## Style rules
- Add full type hints on every public signature and a one-line docstring.
- Never use mutable default arguments (`def f(x: list[int] | None = None)`).
- Catch only specific exceptions. No bare `except:`, and never swallow errors with `pass`.
- Write pure functions with no global state, no I/O, and the standard library only.
- Round money with `round(value, 2)`, or use `decimal.Decimal` when the spec requires exact cents.

## Pattern
```python
import math


def apply_discount(price: float, percent: float) -> float:
    """Return price reduced by percent, rounded to cents."""
    for name, value in (("price", price), ("percent", percent)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a number")
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
    if price < 0 or not 0 <= percent <= 100:
        raise ValueError("price must be >= 0 and percent within [0, 100]")
    return round(price * (1 - percent / 100), 2)
```

## Constraints
- Run `run_static_audit` on every module and fix all issues before handing off.
