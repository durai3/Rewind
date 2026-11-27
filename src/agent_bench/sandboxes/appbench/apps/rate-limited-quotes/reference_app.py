import secrets

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

LIMIT = 3
QUOTES = [
    {"quote": "Simplicity is prerequisite for reliability.", "author": "Edsger Dijkstra"},
    {"quote": "Make it work, make it right, make it fast.", "author": "Kent Beck"},
    {"quote": "Premature optimization is the root of all evil.", "author": "Donald Knuth"},
]


def create_app() -> FastAPI:
    app = FastAPI()
    usage: dict[str, int] = {}

    def check(key: str | None) -> str:
        if not key or key not in usage:
            raise HTTPException(401, "missing or unknown API key")
        return key

    @app.post("/keys", status_code=201)
    def new_key() -> dict:
        key = secrets.token_urlsafe(24)
        usage[key] = 0
        return {"key": key}

    @app.get("/quote")
    def quote(x_api_key: str | None = Header(default=None)):
        key = check(x_api_key)
        if usage[key] >= LIMIT:
            return JSONResponse({"detail": "quota used up"}, status_code=429, headers={"Retry-After": "60"})
        usage[key] += 1
        return QUOTES[(usage[key] - 1) % len(QUOTES)]

    @app.get("/usage")
    def get_usage(x_api_key: str | None = Header(default=None)) -> dict:
        return {"used": usage[check(x_api_key)], "limit": LIMIT}

    return app
