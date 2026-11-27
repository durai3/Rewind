import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def new_key(client):
    r = client.post("/keys")
    assert r.status_code == 201
    return {"X-API-Key": r.json()["key"]}


def test_keys_are_unique_and_long(client):
    keys = {client.post("/keys").json()["key"] for _ in range(10)}
    assert len(keys) == 10 and all(len(k) >= 16 for k in keys)


def test_three_quotes_then_429(client):
    key = new_key(client)
    for _ in range(3):
        r = client.get("/quote", headers=key)
        assert r.status_code == 200 and set(r.json()) == {"quote", "author"}
    r = client.get("/quote", headers=key)
    assert r.status_code == 429 and "retry-after" in r.headers


def test_keys_have_separate_quotas(client):
    a, b = new_key(client), new_key(client)
    for _ in range(4):
        client.get("/quote", headers=a)
    assert client.get("/quote", headers=b).status_code == 200


def test_missing_or_unknown_key_is_401(client):
    assert client.get("/quote").status_code == 401
    assert client.get("/quote", headers={"X-API-Key": "guess"}).status_code == 401
    assert client.get("/usage").status_code == 401


def test_usage_counts_only_served_quotes(client):
    key = new_key(client)
    assert client.get("/usage", headers=key).json() == {"used": 0, "limit": 3}
    for _ in range(5):
        client.get("/quote", headers=key)
    client.get("/usage", headers=key)
    assert client.get("/usage", headers=key).json() == {"used": 3, "limit": 3}
