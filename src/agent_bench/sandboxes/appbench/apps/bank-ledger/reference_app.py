from decimal import ROUND_HALF_UP, Decimal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

CENT = Decimal("0.01")


def cents(value: float) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def out(value: Decimal) -> float | int:
    return int(value) if value == value.to_integral() else float(value)


class AccountIn(BaseModel):
    owner: str

    @field_validator("owner")
    @classmethod
    def _owner(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("owner is required")
        return value.strip()


class Amount(BaseModel):
    amount: float

    @field_validator("amount")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("amount must be positive")
        return value


class TransferIn(Amount):
    source: int = Field(alias="from")
    target: int = Field(alias="to")

    @model_validator(mode="after")
    def _distinct(self) -> "TransferIn":
        if self.source == self.target:
            raise ValueError("cannot transfer to the same account")
        return self


def create_app() -> FastAPI:
    app = FastAPI()
    accounts: dict[int, dict] = {}
    history: dict[int, list[dict]] = {}
    transfers: list[dict] = []

    def find(account_id: int) -> dict:
        if account_id not in accounts:
            raise HTTPException(404, "unknown account")
        return accounts[account_id]

    def view(account: dict) -> dict:
        return {"id": account["id"], "owner": account["owner"], "balance": out(account["balance"])}

    @app.post("/accounts", status_code=201)
    def open_account(body: AccountIn) -> dict:
        account = {"id": len(accounts) + 1, "owner": body.owner, "balance": Decimal(0)}
        accounts[account["id"]] = account
        history[account["id"]] = []
        return view(account)

    @app.get("/accounts/{account_id}")
    def get(account_id: int) -> dict:
        return view(find(account_id))

    @app.post("/accounts/{account_id}/deposit")
    def deposit(account_id: int, body: Amount) -> dict:
        account = find(account_id)
        amount = cents(body.amount)
        account["balance"] += amount
        history[account_id].append({"type": "deposit", "amount": out(amount)})
        return view(account)

    @app.post("/transfers", status_code=201)
    def transfer(body: TransferIn) -> dict:
        source, target = find(body.source), find(body.target)
        amount = cents(body.amount)
        if source["balance"] < amount:
            raise HTTPException(409, "insufficient funds")
        source["balance"] -= amount
        target["balance"] += amount
        history[source["id"]].append({"type": "transfer_out", "amount": out(amount)})
        history[target["id"]].append({"type": "transfer_in", "amount": out(amount)})
        record = {"id": len(transfers) + 1, "from": source["id"], "to": target["id"], "amount": out(amount)}
        transfers.append(record)
        return record

    @app.get("/accounts/{account_id}/history")
    def account_history(account_id: int) -> list[dict]:
        find(account_id)
        return history[account_id]

    return app
