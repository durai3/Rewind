import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def test_create_returns_201_with_first_id(client):
    r = client.post("/todos", json={"title": "  Buy milk  "})
    assert r.status_code == 201
    assert r.json() == {"id": 1, "title": "Buy milk", "done": False}


def test_list_keeps_creation_order(client):
    for title in ("a", "b", "c"):
        client.post("/todos", json={"title": title})
    assert [t["title"] for t in client.get("/todos").json()] == ["a", "b", "c"]


def test_blank_and_too_long_titles_are_rejected(client):
    assert client.post("/todos", json={"title": "   "}).status_code == 422
    assert client.post("/todos", json={"title": "x" * 201}).status_code == 422


def test_get_and_patch(client):
    client.post("/todos", json={"title": "a"})
    r = client.patch("/todos/1", json={"done": True})
    assert r.status_code == 200 and r.json()["done"] is True
    assert client.get("/todos/1").json()["done"] is True


def test_unknown_ids_are_404(client):
    assert client.get("/todos/99").status_code == 404
    assert client.patch("/todos/99", json={"done": True}).status_code == 404
    assert client.delete("/todos/99").status_code == 404


def test_delete_then_ids_are_not_reused(client):
    client.post("/todos", json={"title": "a"})
    client.post("/todos", json={"title": "b"})
    assert client.delete("/todos/2").status_code == 204
    assert client.get("/todos/2").status_code == 404
    assert client.post("/todos", json={"title": "c"}).json()["id"] == 3


def test_each_app_starts_empty():
    first = TestClient(create_app())
    first.post("/todos", json={"title": "a"})
    assert TestClient(create_app()).get("/todos").json() == []
