import pytest
from fastapi.testclient import TestClient

from app import create_app

STRONG = "Str0ng!Passw0rd"


@pytest.fixture
def client():
    return TestClient(create_app())


def signup(client, email, password=STRONG):
    return client.post("/users", json={"email": email, "password": password})


def test_signup(client):
    r = signup(client, "Ada@Acme.io")
    assert r.status_code == 201 and r.json() == {"id": 1, "email": "ada@acme.io"}


@pytest.mark.parametrize(
    ("password", "errors"),
    [("short", ["length", "digit", "uppercase", "symbol"]), ("alllowercaseletters", ["digit", "uppercase", "symbol"]),
     ("NoDigitsHere!!", ["digit"]), ("n0uppercase!!!", ["uppercase"]), ("N0Symbolsatall", ["symbol"])],
)
def test_password_policy(client, password, errors):
    r = signup(client, "a@b.io", password)
    assert r.status_code == 400 and r.json() == {"errors": errors}


def test_invalid_emails(client):
    for email in ("plainaddress", "a@@b.io", "@b.io", "a@nodot"):
        assert signup(client, email).status_code == 422


def test_duplicates_are_case_insensitive(client):
    signup(client, "ada@acme.io")
    assert signup(client, "ADA@ACME.IO").status_code == 409


def test_no_password_in_any_response(client):
    created = signup(client, "ada@acme.io")
    fetched = client.get("/users/1")
    for r in (created, fetched):
        assert STRONG not in r.text and "password" not in r.text.lower() and "hash" not in r.text.lower()
    assert client.get("/users/2").status_code == 404


def test_login(client):
    signup(client, "ada@acme.io")
    assert client.post("/login", json={"email": "ADA@acme.io", "password": STRONG}).json() == {"ok": True}
    assert client.post("/login", json={"email": "ada@acme.io", "password": "Wr0ng!Password"}).status_code == 401
