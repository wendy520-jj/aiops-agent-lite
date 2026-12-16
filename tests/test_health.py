from fastapi.testclient import TestClient

from app.main import app


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_rejects_post():
    with TestClient(app) as client:
        response = client.post("/health")

    assert response.status_code == 405


def test_info_returns_service_and_version():
    with TestClient(app) as client:
        response = client.get("/info")

    assert response.status_code == 200
    assert response.json() == {"service": "AI SRE Agent Lite", "version": "0.1.0"}
