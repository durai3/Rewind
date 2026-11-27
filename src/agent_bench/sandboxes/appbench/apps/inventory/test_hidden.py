import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def add(client, sku, qty, name="Item"):
    return client.post("/items", json={"sku": sku, "name": name, "qty": qty})


def test_create_and_get(client):
    assert add(client, "ABC-1", 5).status_code == 201
    assert client.get("/items/ABC-1").json() == {"sku": "ABC-1", "name": "Item", "qty": 5}


def test_validation_and_duplicates(client):
    assert add(client, "ab", 1).status_code == 422
    assert add(client, "lower-case", 1).status_code == 422
    assert add(client, "OK-SKU", -1).status_code == 422
    assert add(client, "OK-SKU", 1, name=" ").status_code == 422
    assert add(client, "OK-SKU", 1).status_code == 201
    assert add(client, "OK-SKU", 1).status_code == 409


def test_adjust(client):
    add(client, "AAA", 5)
    r = client.post("/items/AAA/adjust", json={"delta": -3})
    assert r.status_code == 200 and r.json()["qty"] == 2


def test_stock_never_goes_negative(client):
    add(client, "AAA", 2)
    assert client.post("/items/AAA/adjust", json={"delta": -3}).status_code == 409
    assert client.get("/items/AAA").json()["qty"] == 2


def test_unknown_items_are_404(client):
    assert client.get("/items/NOPE").status_code == 404
    assert client.post("/items/NOPE/adjust", json={"delta": 1}).status_code == 404


def test_low_stock_listing_is_sorted(client):
    add(client, "CCC", 1)
    add(client, "AAA", 10)
    add(client, "BBB", 3)
    assert [i["sku"] for i in client.get("/items").json()] == ["AAA", "BBB", "CCC"]
    assert [i["sku"] for i in client.get("/items", params={"low_stock": 3}).json()] == ["BBB", "CCC"]
