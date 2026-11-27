import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def post(client, title, body="Body text."):
    return client.post("/posts", json={"title": title, "body": body})


def test_slug_generation(client):
    r = post(client, "  Hello, World!  ")
    assert r.status_code == 201 and r.json() == {"slug": "hello-world", "title": "Hello, World!"}
    assert post(client, "--Rust & Go: 2026 edition--").json()["slug"] == "rust-go-2026-edition"


def test_duplicate_slugs_get_a_suffix(client):
    post(client, "Same")
    assert post(client, "same").json()["slug"] == "same-2"
    assert post(client, "SAME!").json()["slug"] == "same-3"


def test_validation(client):
    assert post(client, "   ").status_code == 422
    assert post(client, "t" * 121).status_code == 422
    assert post(client, "ok", body="  ").status_code == 422


def test_rendering(client):
    post(client, "Post", "This is **bold**, *em* and `code`.\n\nSecond paragraph.")
    r = client.get("/posts/post")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    page = r.text
    assert "<h1>Post</h1>" in page
    assert "<strong>bold</strong>" in page and "<em>em</em>" in page and "<code>code</code>" in page
    assert page.count("<p>") == 2


def test_untrusted_input_is_escaped(client):
    post(client, "<img src=x onerror=alert(1)>", "Hi <script>alert(1)</script> **there**")
    slug = client.get("/posts").json()[0]["slug"]
    page = client.get(f"/posts/{slug}").text
    assert "<script>" not in page and "<img" not in page
    assert "&lt;script&gt;" in page and "<strong>there</strong>" in page


def test_listing_and_404(client):
    post(client, "First")
    post(client, "Second")
    assert [p["slug"] for p in client.get("/posts").json()] == ["second", "first"]
    assert client.get("/posts/nope").status_code == 404
