import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def client():
    return TestClient(create_app())


def convert(client, value, frm, to):
    return client.get("/convert", params={"value": value, "from": frm, "to": to})


@pytest.mark.parametrize(
    ("value", "frm", "to", "expected"),
    [(100, "c", "f", 212.0), (32, "f", "c", 0.0), (0, "c", "k", 273.15), (300, "k", "f", 80.33),
     (1, "mi", "km", 1.61), (5, "km", "m", 5000.0), (1000, "m", "mi", 0.62), (7.5, "km", "km", 7.5)],
)
def test_conversions(client, value, frm, to, expected):
    r = convert(client, value, frm, to)
    assert r.status_code == 200
    assert r.json() == {"value": expected, "unit": to}


def test_unknown_unit_is_400(client):
    assert convert(client, 1, "c", "parsec").status_code == 400


def test_mixing_dimensions_is_400(client):
    assert convert(client, 1, "c", "km").status_code == 400


def test_below_absolute_zero_is_400(client):
    assert convert(client, -1, "k", "c").status_code == 400
    assert convert(client, -300, "c", "f").status_code == 400


def test_missing_or_non_numeric_value_is_422(client):
    assert client.get("/convert", params={"from": "c", "to": "f"}).status_code == 422
    assert convert(client, "warm", "c", "f").status_code == 422
