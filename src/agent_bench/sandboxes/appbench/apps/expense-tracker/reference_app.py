import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, field_validator

CENT = Decimal("0.01")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class ExpenseIn(BaseModel):
    amount: float
    category: str
    date: str

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("amount must be positive")
        return value

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        value = value.strip().lower()
        if not value:
            raise ValueError("category is required")
        return value

    @field_validator("date")
    @classmethod
    def _date(cls, value: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("date must be YYYY-MM-DD")
        date.fromisoformat(value)
        return value


def valid_month(month: str) -> str:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(422, "month must be YYYY-MM")
    return month


def create_app() -> FastAPI:
    app = FastAPI()
    expenses: list[dict] = []

    @app.post("/expenses", status_code=201)
    def add(body: ExpenseIn) -> dict:
        expense = {
            "id": len(expenses) + 1,
            "amount": float(money(body.amount)),
            "category": body.category,
            "date": body.date,
        }
        expenses.append(expense)
        return expense

    @app.get("/expenses")
    def list_expenses(category: str | None = None, month: str | None = None) -> list[dict]:
        rows = expenses
        if category:
            rows = [e for e in rows if e["category"] == category.strip().lower()]
        if month:
            rows = [e for e in rows if e["date"].startswith(valid_month(month) + "-")]
        return sorted(rows, key=lambda e: (e["date"], e["id"]))

    @app.get("/summary")
    def summary(month: str) -> dict:
        valid_month(month)
        totals: dict[str, Decimal] = {}
        for e in expenses:
            if e["date"].startswith(month + "-"):
                totals[e["category"]] = totals.get(e["category"], Decimal(0)) + money(e["amount"])
        return {
            "month": month,
            "total": float(sum(totals.values(), Decimal(0))),
            "by_category": {k: float(v) for k, v in sorted(totals.items())},
        }

    return app
