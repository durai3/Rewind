---
name: api-acceptance-testing
description: "Turns an API spec table into pytest acceptance tests with FastAPI's TestClient: one test per row and per error case, a fresh app per test, redirects, headers and HTML escaping. Use when writing or running tests for an AppBench app."
---

# API acceptance tests

## Fixture
```python
import pytest
from fastapi.testclient import TestClient
from app import create_app

@pytest.fixture
def client():
    return TestClient(create_app())   # fresh state for every test
```

## Procedure
1. Read the spec. Every table row becomes at least one success test and one test per listed error.
2. Assert the exact status code and the exact JSON body for successes.
3. Cover the rules under the table (ordering, rounding, uniqueness, escaping).
4. Redirects: `client.get(url, follow_redirects=False)` and check `r.headers["location"]`.
5. Run `run_tests`; for a quick manual check use `try_requests` with a list of steps,
   e.g. `[{"method": "POST", "path": "/todos", "body": {"title": "a"}}, {"method": "GET", "path": "/todos"}]`.
6. Report each failing test with what the spec expects and what the app returned.

## Constraints
Name files `test_*.py`. Test the spec, not the implementation: never import private helpers.
