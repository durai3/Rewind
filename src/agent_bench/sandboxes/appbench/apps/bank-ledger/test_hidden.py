import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    c = TestClient(create_app())
    c.post("/accounts", json={"owner": "Ada"})
    c.post("/accounts", json={"owner": "Grace"})
    return c


def balance(client, account):
    return client.get(f"/accounts/{account}").json()["balance"]


def test_open_account():
    c = TestClient(create_app())
    r = c.post("/accounts", json={"owner": "Ada"})
    assert r.status_code == 201 and r.json() == {"id": 1, "owner": "Ada", "balance": 0}
    assert c.post("/accounts", json={"owner": "  "}).status_code == 422


def test_deposits_are_exact(client):
    client.post("/accounts/1/deposit", json={"amount": 0.1})
    client.post("/accounts/1/deposit", json={"amount": 0.2})
    assert balance(client, 1) == 0.3
    assert client.post("/accounts/1/deposit", json={"amount": 0}).status_code == 422
    assert client.post("/accounts/9/deposit", json={"amount": 1}).status_code == 404


def test_transfer_moves_money(client):
    client.post("/accounts/1/deposit", json={"amount": 100})
    r = client.post("/transfers", json={"from": 1, "to": 2, "amount": 40.05})
    assert r.status_code == 201
    assert (balance(client, 1), balance(client, 2)) == (59.95, 40.05)


def test_overdraft_is_refused_and_changes_nothing(client):
    client.post("/accounts/1/deposit", json={"amount": 10})
    assert client.post("/transfers", json={"from": 1, "to": 2, "amount": 10.01}).status_code == 409
    assert (balance(client, 1), balance(client, 2)) == (10, 0)


def test_invalid_transfers(client):
    client.post("/accounts/1/deposit", json={"amount": 10})
    assert client.post("/transfers", json={"from": 1, "to": 1, "amount": 1}).status_code == 422
    assert client.post("/transfers", json={"from": 1, "to": 2, "amount": -1}).status_code == 422
    assert client.post("/transfers", json={"from": 1, "to": 9, "amount": 1}).status_code == 404


def test_history(client):
    client.post("/accounts/1/deposit", json={"amount": 50})
    client.post("/transfers", json={"from": 1, "to": 2, "amount": 20})
    assert client.get("/accounts/1/history").json() == [
        {"type": "deposit", "amount": 50},
        {"type": "transfer_out", "amount": 20},
    ]
    assert client.get("/accounts/2/history").json() == [{"type": "transfer_in", "amount": 20}]
    assert client.get("/accounts/9/history").status_code == 404
