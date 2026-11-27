import secrets
import string

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, field_validator

ALPHABET = string.ascii_letters + string.digits


class LinkIn(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")) or len(value) < 9:
            raise ValueError("url must start with http:// or https://")
        return value


def create_app() -> FastAPI:
    app = FastAPI()
    links: dict[str, dict] = {}
    by_url: dict[str, str] = {}

    def new_code() -> str:
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(6))
            if code not in links:
                return code

    @app.post("/links", status_code=201)
    def create(body: LinkIn, response: Response) -> dict:
        if body.url in by_url:
            response.status_code = 200
            code = by_url[body.url]
        else:
            code = new_code()
            links[code] = {"code": code, "url": body.url, "hits": 0}
            by_url[body.url] = code
        return {"code": code, "url": body.url}

    def find(code: str) -> dict:
        if code not in links:
            raise HTTPException(404, "unknown code")
        return links[code]

    @app.get("/r/{code}")
    def redirect(code: str) -> RedirectResponse:
        link = find(code)
        link["hits"] += 1
        return RedirectResponse(link["url"], status_code=307)

    @app.get("/links/{code}")
    def stats(code: str) -> dict:
        return find(code)

    @app.get("/links")
    def all_links() -> list[dict]:
        return list(links.values())

    return app
