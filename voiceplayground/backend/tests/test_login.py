import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("APP_USERNAME", "demo")
    monkeypatch.setenv("APP_PASSWORD", "s3cret-pw")
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    return TestClient(app)


def test_open_when_not_configured(monkeypatch):
    monkeypatch.delenv("APP_USERNAME", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    assert TestClient(app).get("/api/health").status_code == 200


@pytest.mark.parametrize("websocket_path", ["/api/live/ws", "/api/communication/ws"])
def test_requires_login(client, websocket_path):
    assert client.get("/api/health").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/login")
    assert client.get("/healthz").status_code == 200
    assert b"Sign in" in client.get("/login").content
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(websocket_path) as ws:
            ws.receive_text()
    assert e.value.code == 4401


def test_wrong_password(client):
    r = client.post("/login", data={"username": "demo", "password": "nope"}, follow_redirects=False)
    assert r.status_code == 401 and "vp_session" not in r.cookies


def test_login_then_access_and_logout(client):
    r = client.post("/login", data={"username": "demo", "password": "s3cret-pw", "next": "//evil.com"},
                    follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/"  # open redirect blocked
    assert client.get("/api/health").json()["login"] is True
    client.get("/logout")
    client.cookies.clear()
    assert client.get("/api/health").status_code == 401


def test_tampered_cookie(client):
    client.cookies.set("vp_session", "demo|9999999999|deadbeef")
    assert client.get("/api/health").status_code == 401
