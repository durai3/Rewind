import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def sign(client, name, message):
    return client.post("/entries", json={"name": name, "message": message})


def test_sign_returns_201(client):
    r = sign(client, "Ada", "Hello")
    assert r.status_code == 201
    assert r.json() == {"id": 1, "name": "Ada", "message": "Hello"}


def test_entries_are_newest_first(client):
    sign(client, "a", "first")
    sign(client, "b", "second")
    assert [e["message"] for e in client.get("/entries").json()] == ["second", "first"]


def test_validation(client):
    assert sign(client, "", "hi").status_code == 422
    assert sign(client, "a", "   ").status_code == 422
    assert sign(client, "x" * 51, "hi").status_code == 422
    assert sign(client, "a", "m" * 501).status_code == 422


def test_page_is_html_and_lists_entries(client):
    sign(client, "Ada", "Hello there")
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Ada" in r.text and "Hello there" in r.text


def test_page_escapes_untrusted_input(client):
    sign(client, "<b>Mallory</b>", "<script>alert(1)</script>")
    page = client.get("/").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert "<b>Mallory</b>" not in page
