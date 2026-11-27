import html

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, field_validator


class EntryIn(BaseModel):
    name: str
    message: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 50:
            raise ValueError("name must be 1-50 characters")
        return value

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 500:
            raise ValueError("message must be 1-500 characters")
        return value


def create_app() -> FastAPI:
    app = FastAPI()
    entries: list[dict] = []

    @app.post("/entries", status_code=201)
    def sign(body: EntryIn) -> dict:
        entry = {"id": len(entries) + 1, "name": body.name, "message": body.message}
        entries.append(entry)
        return entry

    @app.get("/entries")
    def list_entries() -> list[dict]:
        return list(reversed(entries))

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        items = "".join(
            f"<li><strong>{html.escape(e['name'])}</strong>: {html.escape(e['message'])}</li>"
            for e in reversed(entries)
        )
        return (
            "<!doctype html><html><head><title>Guestbook</title></head>"
            f"<body><h1>Guestbook</h1><ul>{items}</ul></body></html>"
        )

    return app
