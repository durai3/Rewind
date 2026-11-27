import re

import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def test_create_returns_a_six_character_code(client):
    r = client.post("/links", json={"url": "https://example.com/x"})
    assert r.status_code == 201
    assert re.fullmatch(r"[A-Za-z0-9]{6}", r.json()["code"])
    assert r.json()["url"] == "https://example.com/x"


def test_rejects_non_http_urls(client):
    for bad in ("ftp://x.org", "example.com", "javascript:alert(1)", ""):
        assert client.post("/links", json={"url": bad}).status_code == 422


def test_same_url_gets_the_same_code(client):
    first = client.post("/links", json={"url": "https://a.io"})
    again = client.post("/links", json={"url": "https://a.io"})
    assert again.status_code == 200 and again.json()["code"] == first.json()["code"]


def test_distinct_urls_get_distinct_codes(client):
    codes = {client.post("/links", json={"url": f"https://a.io/{i}"}).json()["code"] for i in range(20)}
    assert len(codes) == 20


def test_redirect_and_hit_count(client):
    code = client.post("/links", json={"url": "https://a.io/p"}).json()["code"]
    r = client.get(f"/r/{code}", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "https://a.io/p"
    client.get(f"/r/{code}", follow_redirects=False)
    assert client.get(f"/links/{code}").json()["hits"] == 2


def test_unknown_codes_are_404(client):
    assert client.get("/r/zzzzzz", follow_redirects=False).status_code == 404
    assert client.get("/links/zzzzzz").status_code == 404
