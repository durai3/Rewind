import hashlib
import hmac
import re
import secrets

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator


class SignupIn(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if not re.fullmatch(r"[^@\s]+@[^@\s]*\.[^@\s]*", value) or value.split("@")[1].startswith("."):
            raise ValueError("invalid email")
        return value.lower()


class LoginIn(BaseModel):
    email: str
    password: str


def policy_errors(password: str) -> list[str]:
    checks = [
        ("length", len(password) >= 12),
        ("digit", any(c.isdigit() for c in password)),
        ("uppercase", any(c.isupper() for c in password)),
        ("symbol", any(not c.isalnum() for c in password)),
    ]
    return [name for name, ok in checks if not ok]


def digest(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 50_000)


def create_app() -> FastAPI:
    app = FastAPI()
    users: dict[int, dict] = {}

    @app.post("/users", status_code=201)
    def signup(body: SignupIn):
        errors = policy_errors(body.password)
        if errors:
            return JSONResponse({"errors": errors}, status_code=400)
        if any(u["email"] == body.email for u in users.values()):
            raise HTTPException(409, "email already registered")
        salt = secrets.token_bytes(16)
        user = {"id": len(users) + 1, "email": body.email, "salt": salt, "digest": digest(body.password, salt)}
        users[user["id"]] = user
        return {"id": user["id"], "email": user["email"]}

    @app.get("/users/{user_id}")
    def get(user_id: int) -> dict:
        user = users.get(user_id)
        if user is None:
            raise HTTPException(404, "not found")
        return {"id": user["id"], "email": user["email"]}

    @app.post("/login")
    def login(body: LoginIn) -> dict:
        user = next((u for u in users.values() if u["email"] == body.email.lower()), None)
        if user is None or not hmac.compare_digest(user["digest"], digest(body.password, user["salt"])):
            raise HTTPException(401, "invalid credentials")
        return {"ok": True}

    return app
