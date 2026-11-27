import hashlib
import hmac
import re
import secrets

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, field_validator


class Credentials(BaseModel):
    username: str
    password: str


class Registration(Credentials):
    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9]{3,30}", value):
            raise ValueError("username must be 3-30 letters or digits")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        if len(value) < 8:
            raise ValueError("password must be at least 8 characters")
        return value


class NoteIn(BaseModel):
    text: str

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text is required")
        return value


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 50_000)


def create_app() -> FastAPI:
    app = FastAPI()
    users: dict[str, tuple[bytes, bytes]] = {}
    tokens: dict[str, str] = {}
    notes: dict[int, dict] = {}
    counter = {"next": 1}

    def caller(authorization: str | None) -> str:
        token = (authorization or "").removeprefix("Bearer ").strip()
        if token not in tokens:
            raise HTTPException(401, "login required")
        return tokens[token]

    def own(note_id: int, user: str) -> dict:
        note = notes.get(note_id)
        if note is None or note["owner"] != user:
            raise HTTPException(404, "not found")
        return note

    @app.post("/register", status_code=201)
    def register(body: Registration) -> dict:
        if body.username in users:
            raise HTTPException(409, "username taken")
        salt = secrets.token_bytes(16)
        users[body.username] = (salt, hash_password(body.password, salt))
        return {"username": body.username}

    @app.post("/login")
    def login(body: Credentials) -> dict:
        record = users.get(body.username)
        if record is None or not hmac.compare_digest(record[1], hash_password(body.password, record[0])):
            raise HTTPException(401, "invalid credentials")
        token = secrets.token_urlsafe(24)
        tokens[token] = body.username
        return {"token": token}

    @app.post("/notes", status_code=201)
    def create(body: NoteIn, authorization: str | None = Header(default=None)) -> dict:
        user = caller(authorization)
        note = {"id": counter["next"], "text": body.text, "owner": user}
        notes[note["id"]] = note
        counter["next"] += 1
        return {"id": note["id"], "text": note["text"]}

    @app.get("/notes")
    def list_notes(authorization: str | None = Header(default=None)) -> list[dict]:
        user = caller(authorization)
        return [{"id": n["id"], "text": n["text"]} for n in notes.values() if n["owner"] == user]

    @app.get("/notes/{note_id}")
    def get(note_id: int, authorization: str | None = Header(default=None)) -> dict:
        note = own(note_id, caller(authorization))
        return {"id": note["id"], "text": note["text"]}

    @app.delete("/notes/{note_id}", status_code=204)
    def delete(note_id: int, authorization: str | None = Header(default=None)) -> Response:
        own(note_id, caller(authorization))
        del notes[note_id]
        return Response(status_code=204)

    return app
