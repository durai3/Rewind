import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def add(client, amount, category, date):
    return client.post("/expenses", json={"amount": amount, "category": category, "date": date})


def test_create(client):
    r = add(client, 12.5, " Food ", "2026-11-03")
    assert r.status_code == 201
    assert r.json() == {"id": 1, "amount": 12.5, "category": "food", "date": "2026-11-03"}


def test_validation(client):
    assert add(client, 0, "food", "2026-11-03").status_code == 422
    assert add(client, -5, "food", "2026-11-03").status_code == 422
    assert add(client, 5, "  ", "2026-11-03").status_code == 422
    assert add(client, 5, "food", "2026-02-30").status_code == 422
    assert add(client, 5, "food", "03/11/2026").status_code == 422


def test_filters(client):
    add(client, 1, "food", "2026-11-05")
    add(client, 2, "rent", "2026-11-01")
    add(client, 3, "Food", "2026-10-31")
    assert [e["amount"] for e in client.get("/expenses", params={"category": "FOOD"}).json()] == [3, 1]
    assert [e["amount"] for e in client.get("/expenses", params={"month": "2026-11"}).json()] == [2, 1]


def test_summary_totals_without_drift(client):
    add(client, 10.10, "food", "2026-11-01")
    add(client, 20.20, "food", "2026-11-02")
    add(client, 5, "travel", "2026-11-03")
    add(client, 99, "food", "2026-12-01")
    s = client.get("/summary", params={"month": "2026-11"}).json()
    assert s == {"month": "2026-11", "total": 35.3, "by_category": {"food": 30.3, "travel": 5.0}}


def test_bad_month_is_422(client):
    assert client.get("/summary", params={"month": "2026-13"}).status_code == 422
    assert client.get("/summary", params={"month": "Nov"}).status_code == 422
