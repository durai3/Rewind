---
name: fastapi-service-building
description: "How to build an AppBench service with FastAPI: the create_app factory with per-app state, Pydantic validation, exact status codes, HTML pages that escape user input, and exact money. Use when writing or fixing app.py."
---

# Building a FastAPI service

## Shape of app.py
```python
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, field_validator

class ThingIn(BaseModel):
    name: str
    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name is required")   # becomes a 422
        return v

def create_app() -> FastAPI:
    app = FastAPI()
    things: dict[int, dict] = {}      # state lives INSIDE create_app: a fresh app starts empty

    @app.post("/things", status_code=201)
    def create(body: ThingIn) -> dict: ...
    return app
```

## Status codes
| Situation | Code | How |
|---|---|---|
| Created | 201 | `status_code=201` on the route |
| Deleted, no body | 204 | `return Response(status_code=204)` |
| Unknown id | 404 | `raise HTTPException(404, "not found")` |
| Conflict (duplicate, overlap, overdraft) | 409 | `raise HTTPException(409, ...)` |
| Bad input | 422 | a Pydantic validator raising `ValueError` |
| Custom error body | any | `return JSONResponse({...}, status_code=...)` |

## Pitfalls the hidden tests check
- HTML pages: `from fastapi.responses import HTMLResponse` and `html.escape()` every user value.
- Money: use `decimal.Decimal(str(x))` and round to cents; never sum floats.
- Query names that are Python keywords: `Query(alias="from")`.
- Redirects: `RedirectResponse(url, status_code=307)`.
- Never use eval/exec, pickle or shell calls; the build will not run.
