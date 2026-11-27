import re

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, field_validator


class ItemIn(BaseModel):
    sku: str
    name: str
    qty: int

    @field_validator("sku")
    @classmethod
    def _sku(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z0-9-]{3,20}", value):
            raise ValueError("invalid sku")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name is required")
        return value.strip()

    @field_validator("qty")
    @classmethod
    def _qty(cls, value: int) -> int:
        if value < 0:
            raise ValueError("qty must be >= 0")
        return value


class Adjust(BaseModel):
    delta: int


def create_app() -> FastAPI:
    app = FastAPI()
    items: dict[str, dict] = {}

    def find(sku: str) -> dict:
        if sku not in items:
            raise HTTPException(404, "unknown sku")
        return items[sku]

    @app.post("/items", status_code=201)
    def create(body: ItemIn) -> dict:
        if body.sku in items:
            raise HTTPException(409, "sku exists")
        items[body.sku] = body.model_dump()
        return items[body.sku]

    @app.get("/items/{sku}")
    def get(sku: str) -> dict:
        return find(sku)

    @app.post("/items/{sku}/adjust")
    def adjust(sku: str, body: Adjust) -> dict:
        item = find(sku)
        if item["qty"] + body.delta < 0:
            raise HTTPException(409, "insufficient stock")
        item["qty"] += body.delta
        return item

    @app.get("/items")
    def list_items(low_stock: int | None = None) -> list[dict]:
        rows = sorted(items.values(), key=lambda i: i["sku"])
        if low_stock is not None:
            rows = [i for i in rows if i["qty"] <= low_stock]
        return rows

    return app
