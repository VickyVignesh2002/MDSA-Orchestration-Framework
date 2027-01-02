"""
Tests for the FastAPI dashboard auth flow and query schema.
"""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


def _load_dashboard_app(monkeypatch, tmp_path):
    """Load the dashboard app in a writable, isolated environment."""
    data_dir = tmp_path / "mdsa-data"
    monkeypatch.setenv("MDSA_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MDSA_ENV", "development")
    monkeypatch.setenv("MDSA_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("MDSA_ADMIN_PASSWORD", "TestPass123!")

    # Use an empty registry: the default one in ~/.mdsa lists the developer's real
    # apps, and the dashboard waits for each of them to answer.
    from mdsa.core import app_registry

    registry = app_registry.MDSAAppRegistry(persist_path=str(tmp_path / "apps.json"))
    monkeypatch.setattr(app_registry, "_global_registry", registry)

    from mdsa.core.config import reload_config
    from mdsa.core.db import connection as db_connection
    from mdsa.core.db import init as db_init
    from mdsa.auth import secure_auth

    reload_config()
    db_connection._engine = None
    db_connection._SessionLocal = None
    db_init._engine = None
    secure_auth._secrets = None

    sys.modules.pop("mdsa.ui.dashboard.app", None)
    return importlib.import_module("mdsa.ui.dashboard.app")


def test_dashboard_login_and_auth_me(monkeypatch, tmp_path):
    """The dashboard should authenticate with DB-backed sessions."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)

    with TestClient(dashboard_app.app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "TestPass123!"},
        )

        assert login.status_code == 200
        assert login.json()["username"] == "admin"
        assert login.json()["access_token"]

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["username"] == "admin"
        assert me.json()["role"] == "admin"


def test_api_query_returns_top_level_domain(monkeypatch, tmp_path):
    """/api/query should mirror metadata.domain at the top level."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)

    class DummyOrchestrator:
        def process_request(self, query, context=None):
            return {
                "status": "success",
                "message": "ok",
                "response": "dummy response",
                "metadata": {
                    "domain": "finance",
                    "confidence": 0.99,
                },
            }

    with TestClient(dashboard_app.app) as client:
        dashboard_app.mdsa_orchestrator = DummyOrchestrator()
        dashboard_app.request_history.clear()
        dashboard_app.response_cache.clear()

        client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "TestPass123!"},
        )

        response = client.post(
            "/api/query",
            json={"query": "Transfer funds", "context": {"priority": "high"}},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["domain"] == "finance"
        assert payload["metadata"]["domain"] == "finance"
        assert payload["response"] == "dummy response"


PROTECTED_ENDPOINTS = [
    ("GET", "/api/requests"),
    ("POST", "/api/requests/track"),
    ("GET", "/api/metrics"),
    ("POST", "/api/rag/query"),
    ("GET", "/api/rag/documents/all"),
    ("GET", "/api/rag/stats"),
    ("GET", "/api/rag"),
    ("GET", "/api/apps"),
    ("GET", "/api/domains"),
    ("GET", "/api/models"),
    ("GET", "/api/visualization-data"),
]


def test_data_endpoints_require_login_or_service_key(monkeypatch, tmp_path):
    """Query history and knowledge-base content must not be public."""
    monkeypatch.setenv("MDSA_SERVICE_KEY", "service-key-for-tests")
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    record = {"query": "patient record", "domain": "medical", "status": "ok"}
    key = {"X-MDSA-Service-Key": "service-key-for-tests"}

    with TestClient(dashboard_app.app) as client:
        for method, url in PROTECTED_ENDPOINTS:
            assert client.request(method, url, json=record).status_code == 401, url
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/metrics") as socket:
                socket.receive_json()
        assert client.get("/api/health").status_code == 200

        # A service key lets registered apps push and search, but not read history.
        assert client.post("/api/requests/track", json=record, headers=key).status_code == 200
        bad = {"X-MDSA-Service-Key": "wrong"}
        assert client.post("/api/requests/track", json=record, headers=bad).status_code == 401
        assert client.get("/api/requests", headers=key).status_code == 401

        client.post("/api/auth/login", json={"username": "admin", "password": "TestPass123!"})
        history = client.get("/api/requests")
        assert history.status_code == 200
        assert history.json()["requests"][-1]["query"] == "patient record"
        with client.websocket_connect("/ws/metrics") as socket:
            assert "requests" in socket.receive_json()


def test_service_key_is_refused_when_not_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("MDSA_SERVICE_KEY", raising=False)
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    with TestClient(dashboard_app.app) as client:
        response = client.post("/api/requests/track", json={}, headers={"X-MDSA-Service-Key": ""})
        assert response.status_code == 401


def test_other_users_queries_need_an_admin(monkeypatch, tmp_path):
    """A viewer may see metrics, but not query history or full documents."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    with TestClient(dashboard_app.app) as client:
        viewer = {"id": 2, "username": "viewer", "role": "viewer"}
        monkeypatch.setattr(dashboard_app, "secure_get_current_user", lambda token, db: viewer)
        headers = {"Authorization": "Bearer any"}
        assert client.get("/api/requests", headers=headers).status_code == 403
        assert client.get("/api/rag/documents/all", headers=headers).status_code == 403
        search = client.post("/api/rag/query", json={"query": "x"}, headers=headers)
        assert search.status_code == 403
        assert client.get("/api/metrics", headers=headers).status_code == 200


def test_metrics_stream_stops_after_logout(monkeypatch, tmp_path):
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    with TestClient(dashboard_app.app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "TestPass123!"})
        with client.websocket_connect("/ws/metrics") as socket:
            socket.receive_json()
            monkeypatch.setattr(dashboard_app, "secure_get_current_user", lambda token, db: None)
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
        assert closed.value.code == 1008


def test_rag_search_takes_its_query_from_the_body(monkeypatch, tmp_path):
    monkeypatch.setenv("MDSA_SERVICE_KEY", "service-key-for-tests")
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    key = {"X-MDSA-Service-Key": "service-key-for-tests"}
    with TestClient(dashboard_app.app) as client:
        assert client.post("/api/rag/query?query=secret", headers=key).status_code == 422
        for top_k in (0, 21):
            body = {"query": "x", "top_k": top_k}
            assert client.post("/api/rag/query", json=body, headers=key).status_code == 422
        found = client.post("/api/rag/query", json={"query": "x", "domain_id": "d"}, headers=key)
        assert found.status_code in (200, 503)


def test_query_returns_retrieved_documents_only_to_admins(monkeypatch, tmp_path):
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)

    class DummyOrchestrator:
        def process_request(self, query, context=None):
            return {
                "status": "success",
                "response": "answer",
                "metadata": {"domain": "finance"},
                "rag_context": [{"content": "internal document"}],
            }

    role = {}
    monkeypatch.setattr(
        dashboard_app, "secure_get_current_user", lambda token, db: {"username": "u", **role}
    )
    with TestClient(dashboard_app.app) as client:
        dashboard_app.mdsa_orchestrator = DummyOrchestrator()
        dashboard_app.response_cache.clear()
        # Viewer first (fresh), then admin and viewer again (both from the cache).
        for name, sees_documents in (("viewer", False), ("admin", True), ("viewer", False)):
            role["role"] = name
            reply = client.post(
                "/api/query", json={"query": "q"}, headers={"Authorization": "Bearer any"}
            ).json()
            assert reply["response"] == "answer"
            assert ("rag_context" in reply) is sees_documents
