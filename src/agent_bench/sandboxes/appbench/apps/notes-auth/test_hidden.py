import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def login(client, username, password="password123"):
    client.post("/register", json={"username": username, "password": password})
    token = client.post("/login", json={"username": username, "password": password}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_register_never_echoes_the_password(client):
    r = client.post("/register", json={"username": "ada", "password": "password123"})
    assert r.status_code == 201 and r.json() == {"username": "ada"}
    assert "password123" not in r.text


def test_register_validation_and_duplicates(client):
    assert client.post("/register", json={"username": "ab", "password": "password123"}).status_code == 422
    assert client.post("/register", json={"username": "ada!", "password": "password123"}).status_code == 422
    assert client.post("/register", json={"username": "ada", "password": "short"}).status_code == 422
    client.post("/register", json={"username": "ada", "password": "password123"})
    assert client.post("/register", json={"username": "ada", "password": "password456"}).status_code == 409


def test_wrong_password_is_401(client):
    client.post("/register", json={"username": "ada", "password": "password123"})
    assert client.post("/login", json={"username": "ada", "password": "nope-nope"}).status_code == 401
    assert client.post("/login", json={"username": "ghost", "password": "password123"}).status_code == 401


def test_notes_need_a_valid_token(client):
    assert client.get("/notes").status_code == 401
    assert client.get("/notes", headers={"Authorization": "Bearer forged"}).status_code == 401
    assert client.post("/notes", json={"text": "x"}).status_code == 401


def test_create_and_list_own_notes(client):
    ada = login(client, "ada")
    assert client.post("/notes", json={"text": "first"}, headers=ada).status_code == 201
    client.post("/notes", json={"text": "second"}, headers=ada)
    assert [n["text"] for n in client.get("/notes", headers=ada).json()] == ["first", "second"]
    assert client.post("/notes", json={"text": "  "}, headers=ada).status_code == 422


def test_other_users_cannot_read_or_delete(client):
    ada, bob = login(client, "ada"), login(client, "bob")
    note = client.post("/notes", json={"text": "ada's secret"}, headers=ada).json()
    assert client.get("/notes", headers=bob).json() == []
    assert client.get(f"/notes/{note['id']}", headers=bob).status_code == 404
    assert client.delete(f"/notes/{note['id']}", headers=bob).status_code == 404
    assert client.get(f"/notes/{note['id']}", headers=ada).status_code == 200


def test_owner_can_delete(client):
    ada = login(client, "ada")
    note = client.post("/notes", json={"text": "temp"}, headers=ada).json()
    assert client.delete(f"/notes/{note['id']}", headers=ada).status_code == 204
    assert client.get(f"/notes/{note['id']}", headers=ada).status_code == 404
