import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def book(client, room, start, end):
    return client.post("/bookings", json={"room": room, "start": f"2026-12-01T{start}", "end": f"2026-12-01T{end}"})


def test_create(client):
    r = book(client, "orchid", "09:00", "10:00")
    assert r.status_code == 201
    assert r.json() == {"id": 1, "room": "orchid", "start": "2026-12-01T09:00", "end": "2026-12-01T10:00"}


def test_end_must_follow_start(client):
    assert book(client, "orchid", "10:00", "09:00").status_code == 422
    assert book(client, "orchid", "10:00", "10:00").status_code == 422
    assert client.post("/bookings", json={"room": "orchid", "start": "tomorrow", "end": "later"}).status_code == 422


def test_overlaps_are_refused(client):
    book(client, "orchid", "09:00", "10:00")
    assert book(client, "orchid", "09:30", "11:00").status_code == 409
    assert book(client, "orchid", "08:00", "09:01").status_code == 409
    assert book(client, "orchid", "08:00", "12:00").status_code == 409


def test_back_to_back_and_other_rooms_are_fine(client):
    book(client, "orchid", "09:00", "10:00")
    assert book(client, "orchid", "10:00", "11:00").status_code == 201
    assert book(client, "lotus", "09:00", "10:00").status_code == 201


def test_schedule_is_sorted(client):
    book(client, "orchid", "14:00", "15:00")
    book(client, "orchid", "09:00", "10:00")
    starts = [b["start"][-5:] for b in client.get("/rooms/orchid/bookings").json()]
    assert starts == ["09:00", "14:00"]


def test_cancel_frees_the_slot(client):
    booking = book(client, "orchid", "09:00", "10:00").json()
    assert client.delete(f"/bookings/{booking['id']}").status_code == 204
    assert book(client, "orchid", "09:00", "10:00").status_code == 201
    assert client.delete("/bookings/999").status_code == 404
