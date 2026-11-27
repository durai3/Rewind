import html
import re

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, field_validator


class PostIn(BaseModel):
    title: str
    body: str

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 120:
            raise ValueError("title must be 1-120 characters")
        return value

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body is required")
        return value


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "post"


def render(text: str) -> str:
    paragraphs = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    out = []
    for paragraph in paragraphs:
        safe = html.escape(paragraph)
        safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
        safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
        safe = re.sub(r"\*(.+?)\*", r"<em>\1</em>", safe)
        out.append(f"<p>{safe}</p>")
    return "".join(out)


def create_app() -> FastAPI:
    app = FastAPI()
    posts: dict[str, dict] = {}
    order: list[str] = []

    @app.post("/posts", status_code=201)
    def create(body: PostIn) -> dict:
        base = slugify(body.title)
        slug, n = base, 2
        while slug in posts:
            slug, n = f"{base}-{n}", n + 1
        posts[slug] = {"slug": slug, "title": body.title, "body": body.body}
        order.append(slug)
        return {"slug": slug, "title": body.title}

    @app.get("/posts")
    def list_posts() -> list[dict]:
        return [{"slug": s, "title": posts[s]["title"]} for s in reversed(order)]

    @app.get("/posts/{slug}", response_class=HTMLResponse)
    def page(slug: str) -> str:
        post = posts.get(slug)
        if post is None:
            raise HTTPException(404, "not found")
        return (
            f"<!doctype html><html><head><title>{html.escape(post['title'])}</title></head><body>"
            f"<h1>{html.escape(post['title'])}</h1>{render(post['body'])}</body></html>"
        )

    return app
