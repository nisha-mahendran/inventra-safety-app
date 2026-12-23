from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_health_returns_healthy_status() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_root_serves_frontend_shell() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>Calculator</title>" in response.text


def test_static_assets_are_served() -> None:
    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert "api/incidents" in response.text
