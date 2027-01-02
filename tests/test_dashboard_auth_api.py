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

    from mdsa.core import rate_limit

    # The login limit is counted per process, so earlier tests would use it up.
    monkeypatch.setattr(rate_limit, "_rate_limiter", None)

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


def test_dashboard_pages_show_real_values(monkeypatch, tmp_path):
    """Problems found by opening the dashboard in a browser."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    import mdsa

    with TestClient(dashboard_app.app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "TestPass123!"})

        # The monitor page shows these directly; objects appeared as "[object Object]".
        metrics = client.get("/api/metrics").json()
        for key in ("total_domains", "total_requests", "total_models", "rag_documents"):
            assert isinstance(metrics[key], int), key

        assert client.get("/api/health").json()["version"] == mdsa.__version__

        assert f"visualizations.js?v={mdsa.__version__}" in client.get("/admin/monitor").text

        for page in ("/admin/rag", "/admin/models", "/admin/tools"):
            assert ">admin</strong>" in client.get(page).text, page


def test_model_page_escapes_domain_text_inside_script(monkeypatch, tmp_path):
    """A registered app controls its domain names, so they must not close the script."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    payload = "</script><script>alert(1)</script>"

    async def fake_domains():
        return {"domains": [{"domain_id": "x", "name": payload, "description": payload}], "count": 1}

    monkeypatch.setattr(dashboard_app, "list_domains", fake_domains)
    with TestClient(dashboard_app.app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "TestPass123!"})
        page = client.get("/admin/models")
        assert page.status_code == 200
        assert payload not in page.text
        assert "alert(1)" in page.text  # the name still reaches the page, escaped


def test_tracked_requests_cannot_break_monitoring(monkeypatch, tmp_path):
    """Apps report their own requests, so a bad record must be refused, not stored."""
    dashboard_app = _load_dashboard_app(monkeypatch, tmp_path)
    monkeypatch.setenv("MDSA_SERVICE_KEY", "service-key")
    key = {"X-MDSA-Service-Key": "service-key"}

    with TestClient(dashboard_app.app) as client:
        for bad in (
            {"timestamp": "not a date"},
            {"timestamp": "0001-01-01T00:00:00+14:00"},
            {"latency_ms": "slow"},
            {"latency_ms": "NaN"},
            {"latency_ms": 1e308},
            {"domain": ["x"]},
            {"response_preview": 5},
        ):
            assert client.post("/api/requests/track", json=bad, headers=key).status_code == 422, bad

        for good in ({}, {"timestamp": "2026-01-02T10:00:00"}, {"timestamp": "2026-01-02T10:00:00Z", "latency_ms": 5}):
            assert client.post("/api/requests/track", json=good, headers=key).status_code == 200, good

        assert dashboard_app.get_current_metrics()["requests"]["total"] == 3
        assert all("+" not in r["timestamp"] and "Z" not in r["timestamp"] for r in dashboard_app.request_history)
        client.post("/api/auth/login", json={"username": "admin", "password": "TestPass123!"})
        assert client.get("/api/visualization-data").status_code == 200
        with client.websocket_connect("/ws/metrics") as feed:
            assert feed.receive_json()["requests"] == {"total": 3, "recent": 1}
