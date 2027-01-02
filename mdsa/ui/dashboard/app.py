"""
MDSA Framework Monitoring Dashboard

FastAPI-based real-time monitoring UI for Multi-Domain Specialized Agentic Orchestration framework.
Provides visualization of domains, models, RAG, metrics, and request flows.

Routes:
- GET /welcome - Landing page
- GET /monitor - Real-time monitoring dashboard
- GET /api/health - Health check
- GET /api/domains - List all domains
- GET /api/models - List loaded models
- GET /api/metrics - System metrics
- GET /api/requests - Request history
- POST /api/query - Process query through MDSA
- WS /ws/metrics - WebSocket for real-time metrics

Usage:
    python mdsa/ui/dashboard/app.py

Then open: http://localhost:9000/welcome
"""

import os
import sys
import hmac
import json
import logging
import asyncio
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path

# Load environment variables from .env file (if exists)
try:
    from dotenv import load_dotenv
    # Path: mdsa/ui/dashboard/app.py -> project root
    project_root = Path(__file__).parent.parent.parent.parent
    env_file = project_root / ".env"
    if env_file.exists():
        load_dotenv(env_file)
        print(f"[INFO] Loaded environment variables from: {env_file}")
except ImportError:
    pass  # python-dotenv not required
except Exception as e:
    print(f"[WARN] Could not load .env file: {e}")

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Response, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.requests import HTTPConnection, Request
from pydantic import BaseModel, Field, field_validator
import uvicorn

# Add project root to path (mdsa/ui/dashboard/app.py -> project_root)
PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from mdsa import __version__
from mdsa.core.orchestrator import TinyBERTOrchestrator
from mdsa.config.ports import MDSA_DASHBOARD_PORT
from mdsa.domains.registry import DomainRegistry
from mdsa.models.loader import ModelLoader
from mdsa.memory.dual_rag import DualRAG

# Database-backed auth (v2.1.0)
from mdsa.auth.secure_auth import (
    create_access_token as secure_create_access_token,
    authenticate_user as secure_authenticate_user,
    get_current_user as secure_get_current_user,
    create_session as secure_create_session,
    revoke_session as secure_revoke_session,
    has_required_role as secure_has_required_role,
)
from mdsa.core.db.connection import get_session
from mdsa.core.db.models import User, Session as DBSession
from mdsa.core.db.init import get_db_session
from sqlalchemy.orm import Session as SQLSession
from fastapi import Depends

# Rate limiting
from mdsa.core.rate_limit import (
    login_rate_limit,
    api_rate_limit,
    upload_rate_limit,
    query_rate_limit
)
from mdsa.audit import AuditLogger, describe_query

# Initialize logger
logger = logging.getLogger(__name__)

# Initialize FastAPI
app = FastAPI(
    title="MDSA Monitoring Dashboard",
    description="Real-time monitoring and visualization for Multi-Domain Specialized Agentic Orchestration Framework",
    version=__version__
)

# Setup templates and static files
BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["mdsa_version"] = __version__  # lets browsers drop cached scripts after an upgrade
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# Rate limit error handler
@app.exception_handler(429)
async def rate_limit_handler(request: Request, exc: HTTPException):
    """Handle rate limit errors with user-friendly messages."""
    return JSONResponse(
        status_code=429,
        content={
            "error": "rate_limit_exceeded",
            "message": "Too many requests. Please slow down.",
            "retry_after": exc.headers.get("Retry-After", 60)
        },
        headers=exc.headers
    )

# CORS configuration
def configure_cors(app: FastAPI):
    """Configure CORS based on environment.

    In production: Uses MDSA_CORS_ORIGINS environment variable
    In development: Allows localhost ports (3000, 8000, 9000)
    """
    from mdsa.core.config import get_config
    import os

    config = get_config()

    # Get origins from environment
    origins_env = os.getenv("MDSA_CORS_ORIGINS", "")

    if config.env == "production":
        # Production: Strict CORS
        if not origins_env:
            logger.warning("Production but MDSA_CORS_ORIGINS not set!")
            origins = []
        else:
            origins = [o.strip() for o in origins_env.split(",")]
    else:
        # Development: Permissive localhost
        origins = [
            "http://localhost:3000",
            "http://localhost:8000",
            "http://localhost:9000",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:8000",
            "http://127.0.0.1:9000",
        ] if not origins_env else [o.strip() for o in origins_env.split(",")]

    # Allow all in dev if wildcard
    allow_all = config.env == "development" and "*" in origins_env

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if allow_all else origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
        expose_headers=["X-RateLimit-Limit", "X-RateLimit-Remaining"],
        max_age=600  # Cache preflight for 10 minutes
    )

    logger.info(f"CORS configured: {len(origins)} origins allowed")

# Apply CORS
configure_cors(app)

# Load configuration
from mdsa.core.config import get_config
app_config = get_config()

# Global MDSA instance (will be initialized on startup)
mdsa_orchestrator: Optional[TinyBERTOrchestrator] = None
domain_registry: Optional[DomainRegistry] = None
model_loader: Optional[ModelLoader] = None
dual_rag: Optional[DualRAG] = None

# Request history storage
request_history: List[Dict] = []
MAX_HISTORY = app_config.orchestrator.max_request_history

# Track connection errors to avoid log flooding (only log once per endpoint)
_connection_errors_logged: set = set()

# Response cache for performance optimization
from functools import lru_cache
import hashlib

response_cache: Dict[str, Dict] = {}
CACHE_MAX_SIZE = app_config.orchestrator.max_cache_size
audit_logger = AuditLogger()

def cache_key(query: str, context: Optional[Dict] = None) -> str:
    """Generate cache key from query and context"""
    content = query + str(sorted(context.items()) if context else "")
    return hashlib.md5(content.encode()).hexdigest()

# WebSocket connections
active_connections: List[WebSocket] = []


# ============================================================================
# Pydantic Models
# ============================================================================

class QueryRequest(BaseModel):
    """Query request model"""
    query: str
    context: Optional[Dict] = None


class DomainInfo(BaseModel):
    """Domain information model"""
    domain_id: str
    model_name: str
    description: str
    keywords: List[str]
    status: str


class LoginRequest(BaseModel):
    """Login request model"""
    username: str
    password: str


class LoginResponse(BaseModel):
    """Login response model"""
    access_token: str
    token_type: str = "bearer"
    username: str


class AgentDeclarationLoadRequest(BaseModel):
    """Load agent declarations from a YAML/JSON path."""
    file_path: str


class MCPRegisterRequest(BaseModel):
    """Register an MCP connector."""
    name: str
    endpoint: str
    transport: str = "http"
    auth_type: str = "none"
    timeout_seconds: int = 3
    metadata: Optional[Dict[str, Any]] = None


class TrackedRequest(BaseModel):
    """A request reported by a registered app. Bad values would break the monitor page."""
    timestamp: datetime = Field(default_factory=datetime.now)
    query: str = ""
    domain: str = "unknown"
    status: str = "unknown"
    latency_ms: float = Field(default=0, ge=0, le=86_400_000, allow_inf_nan=False)  # at most a day
    response_preview: str = ""
    app_id: str = "unknown"

    @field_validator("timestamp")
    @classmethod
    def _to_local_time(cls, value: datetime) -> datetime:
        """Use naive local time, like the dashboard's own records."""
        try:
            return value.astimezone().replace(tzinfo=None) if value.tzinfo else value
        except (OverflowError, OSError) as e:
            raise ValueError("timestamp is out of range") from e


class RagQueryRequest(BaseModel):
    """Knowledge-base search. Sent as a body so query text stays out of URLs and access logs."""
    query: str
    domain_id: str = "general"
    top_k: int = Field(default=5, ge=1, le=20)
    search_local: bool = True
    search_global: bool = True


def _get_request_token(request: HTTPConnection) -> Optional[str]:
    """Extract a bearer token from the request header or cookie."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]

    token = request.cookies.get("access_token")
    if token and token.startswith("Bearer "):
        return token[7:]
    return token


def _get_request_user(request: Request) -> Optional[Dict[str, Any]]:
    """Return the authenticated user attached by the auth decorator."""
    return getattr(request.state, "user", None)


def _get_session_user(connection: HTTPConnection) -> Optional[Dict[str, Any]]:
    """Return the user behind an HTTP or WebSocket connection's live login session."""
    token = _get_request_token(connection)
    if not token:
        return None
    db = get_session()
    try:
        return secure_get_current_user(token, db) or None
    finally:
        db.close()


def require_api_access(request: Request) -> None:
    """
    Dependency: require a login session.

    Used as a route dependency, not a decorator, because pages in this module also
    call these endpoint functions directly.
    """
    if not _get_session_user(request):
        raise HTTPException(status_code=401, detail="Not authenticated")


def require_admin_access(request: Request) -> None:
    """Dependency: require an admin or owner, for other users' queries and full documents."""
    user = _get_session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not secure_has_required_role(user.get("role", ""), "admin"):
        raise HTTPException(status_code=403, detail="Privileged role required")


def _without_documents(result: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Return a query result with the retrieved documents removed unless the user is an admin.

    Returns a copy, so the cached result keeps its documents. The answer itself can still
    draw on, or quote, the knowledge base.
    """
    if user and secure_has_required_role(user.get("role", ""), "admin"):
        return result
    return {key: value for key, value in result.items() if key != "rag_context"}


def _has_service_key(request: Request) -> bool:
    """Return True when a registered application sent the key in MDSA_SERVICE_KEY."""
    expected = os.getenv("MDSA_SERVICE_KEY", "")
    provided = request.headers.get("X-MDSA-Service-Key", "")
    return bool(expected) and hmac.compare_digest(provided.encode(), expected.encode())


def require_service_access(request: Request) -> None:
    """Dependency: require the service key or any login session."""
    if not _has_service_key(request):
        require_api_access(request)


def require_document_access(request: Request) -> None:
    """Dependency: require the service key or an admin, as results contain document text."""
    if not _has_service_key(request):
        require_admin_access(request)


def require_auth_db(redirect_to_login: bool = True):
    """Database-backed authentication decorator."""
    from functools import wraps
    import inspect

    def decorator(func):
        @wraps(func)
        async def wrapper(
            request: Request,
            *args,
            **kwargs
        ):
            token = _get_request_token(request)

            if not token:
                if redirect_to_login:
                    return RedirectResponse(url="/login", status_code=302)
                raise HTTPException(status_code=401, detail="Not authenticated")

            db = get_session()
            try:
                user = secure_get_current_user(token, db)
                if not user:
                    if redirect_to_login:
                        return RedirectResponse(url="/login", status_code=302)
                    raise HTTPException(status_code=401, detail="Invalid session")

                request.state.user = user
                expects_request = False
                try:
                    parameters = list(inspect.signature(func).parameters.values())
                    expects_request = bool(parameters) and parameters[0].name == "request"
                except (TypeError, ValueError):
                    expects_request = False

                if expects_request:
                    return await func(request, *args, **kwargs)
                return await func(*args, **kwargs)
            finally:
                db.close()

        return wrapper

    return decorator


def require_admin_db():
    """Database-backed privileged requirement decorator (admin/owner)."""
    from functools import wraps
    import inspect

    def decorator(func):
        @wraps(func)
        async def wrapper(
            request: Request,
            *args,
            **kwargs
        ):
            token = _get_request_token(request)
            if not token:
                raise HTTPException(status_code=401, detail="Not authenticated")

            db = get_session()
            try:
                user = secure_get_current_user(token, db)
                if not user or not secure_has_required_role(user.get("role", ""), "admin"):
                    raise HTTPException(status_code=403, detail="Privileged role required")

                request.state.user = user
                expects_request = False
                try:
                    parameters = list(inspect.signature(func).parameters.values())
                    expects_request = bool(parameters) and parameters[0].name == "request"
                except (TypeError, ValueError):
                    expects_request = False

                if expects_request:
                    return await func(request, *args, **kwargs)
                return await func(*args, **kwargs)
            finally:
                db.close()

        return wrapper

    return decorator


# ============================================================================
# Startup/Shutdown Events
# ============================================================================

@app.on_event("startup")
async def startup_event():
    """Initialize MDSA components on startup"""
    global mdsa_orchestrator, domain_registry, model_loader, dual_rag

    # Fix Windows console encoding
    import sys
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except:
            pass

    print("="*60)
    print("MDSA Monitoring Dashboard Starting...")
    print("="*60)

    try:
        # Initialize database (v2.1.0)
        print("[INIT] Initializing database...")
        from mdsa.core.db.init import init_database, create_default_admin
        engine = init_database()
        create_default_admin(engine)
        print("[OK] Database initialized")

        # Initialize orchestrator (it creates its own internal components)
        mdsa_orchestrator = TinyBERTOrchestrator(
            enable_reasoning=True,
            complexity_threshold=app_config.orchestrator.complexity_threshold
        )

        # Access orchestrator's internal components for API endpoints
        domain_registry = mdsa_orchestrator.domains  # Access internal domain registry

        # Reuse orchestrator RAG backend to keep local/global retrieval unified.
        dual_rag = mdsa_orchestrator.dual_rag
        if dual_rag is None:
            dual_rag = DualRAG(max_global_docs=10000, max_local_docs=1000)
            mdsa_orchestrator.dual_rag = dual_rag
            mdsa_orchestrator.enable_rag = True

        # RAG system initialized - documents will be loaded from registered apps
        # or uploaded via the dashboard. No pre-loaded knowledge base.
        rag_doc_count = 0
        print(f"[OK] RAG initialized (empty - ready for document uploads)")

        print("[OK] MDSA orchestrator initialized")
        print("[OK] DualRAG system initialized")
        print("[OK] Dashboard ready")
        print("\nAccess dashboard at: http://localhost:9000/welcome")
        print("="*60)

    except Exception as e:
        print(f"[ERROR] Initialization error: {e}")
        import traceback
        traceback.print_exc()


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""
    print("\nShutting down MDSA Dashboard...")
    try:
        from mdsa.core.db import connection as db_connection
        if db_connection._engine is not None:
            db_connection._engine.dispose()
            db_connection._engine = None
            db_connection._SessionLocal = None
    except Exception as exc:
        logger.debug("Database cleanup during shutdown failed: %s", exc)


# ============================================================================
# WebSocket Manager
# ============================================================================

async def broadcast_metrics():
    """Broadcast metrics to all connected WebSocket clients"""
    while True:
        if active_connections:
            metrics = get_current_metrics()
            for connection in active_connections:
                try:
                    await connection.send_json(metrics)
                except:
                    active_connections.remove(connection)
        await asyncio.sleep(2)  # Update every 2 seconds


# ============================================================================
# Page Routes
# ============================================================================

@app.get("/", response_class=HTMLResponse)
@app.get("/welcome", response_class=HTMLResponse)
async def welcome_page(request: Request):
    """Landing page with framework overview"""
    # Get aggregated data from all registered apps
    domains_response = await list_domains()
    models_response = await list_models()
    rag_response = await get_rag_stats()
    metrics_response = await get_metrics()
    apps_response = await list_registered_apps()

    domains_list = domains_response.get('domains', [])

    stats = {
        "total_domains": domains_response.get('count', 0),
        "total_requests": metrics_response.get('total_requests', 0),
        "active_models": models_response.get('count', 0),
        "rag_documents": rag_response.get('total_documents', 0),
        "total_apps": apps_response.get('count', 0)
    }

    # Get registered apps for display
    apps_list = apps_response.get('apps', [])

    # This page is public: visitors see totals, logged-in users see the details.
    signed_in = _get_session_user(request) is not None
    if not signed_in:
        domains_list, apps_list = [], []

    return templates.TemplateResponse(
        request,
        "welcome.html",
        {
            "request": request,
            "stats": stats,
            "domains": domains_list,
            "apps": apps_list,
            "signed_in": signed_in
        }
    )


@app.get("/admin/monitor", response_class=HTMLResponse)
@require_admin_db()
async def admin_monitor_page(request: Request):
    """Real-time monitoring dashboard with visualizations (admin)"""
    user = _get_request_user(request)
    return templates.TemplateResponse(
        request,
        "monitor.html",
        {"request": request, "user": user}
    )


@app.get("/monitor", response_class=RedirectResponse)
async def monitor_page_redirect():
    """Redirect /monitor to /admin/monitor"""
    return RedirectResponse(url="/admin/monitor", status_code=301)


@app.get("/admin/domains", response_class=HTMLResponse)
@require_admin_db()
async def admin_domains_page(request: Request):
    """Domains management UI page (admin)"""
    user = _get_request_user(request)
    domains_response = await list_domains()
    domains_list = domains_response.get('domains', [])

    return templates.TemplateResponse(
        request,
        "domains.html",
        {
            "request": request,
            "user": user,
            "domains": domains_list,
            "count": domains_response.get('count', 0)
        }
    )


@app.get("/domains", response_class=RedirectResponse)
async def domains_page_redirect():
    """Redirect /domains to /admin/domains"""
    return RedirectResponse(url="/admin/domains", status_code=301)


@app.get("/models", response_class=RedirectResponse)
async def models_page_redirect():
    """Redirect /models to /admin/models"""
    return RedirectResponse(url="/admin/models", status_code=301)


@app.get("/rag", response_class=RedirectResponse)
async def rag_page_redirect():
    """Redirect /rag to /admin/rag"""
    return RedirectResponse(url="/admin/rag", status_code=301)


# ============================================================================
# Authentication Routes
# ============================================================================

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, db: SQLSession = Depends(get_db_session)):
    """Login page"""
    # Check if already logged in
    token = _get_request_token(request)
    user = secure_get_current_user(token, db) if token else None
    if user:
        return RedirectResponse(url="/welcome", status_code=302)

    return templates.TemplateResponse(
        request,
        "login.html",
        {"request": request}
    )


@app.post("/api/auth/login", response_model=LoginResponse)
@login_rate_limit()
async def login(
    login_request: LoginRequest,
    response: Response,
    db: SQLSession = Depends(get_db_session)
):
    """
    Authenticate user with database and create session.

    Returns JWT token in response body and sets HTTP-only cookie.
    """
    # Authenticate against database
    user = secure_authenticate_user(
        login_request.username,
        login_request.password,
        db
    )

    if not user:
        audit_logger.log(
            actor=login_request.username,
            action="login",
            resource="auth/session",
            outcome="failure",
            details={"reason": "invalid_credentials"},
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password"
        )

    # Create JWT token
    from datetime import timedelta
    access_token = secure_create_access_token(
        user_id=user['id'],
        username=user['username'],
        role=user['role'],
        expires_delta=timedelta(hours=8)
    )

    # Create session in database
    from datetime import datetime
    secure_create_session(
        user_id=user['id'],
        token=access_token,
        expires_at=datetime.utcnow() + timedelta(hours=8),
        ip_address=None,
        user_agent=None,
        db=db
    )

    # Set HTTP-only cookie
    response.set_cookie(
        key="access_token",
        value=f"Bearer {access_token}",
        httponly=True,
        max_age=28800,  # 8 hours
        samesite="lax",
        secure=False  # Set True in production with HTTPS
    )

    audit_logger.log(
        actor=user["username"],
        action="login",
        resource="auth/session",
        outcome="success",
        details={"role": user.get("role", "unknown")},
    )

    return LoginResponse(
        access_token=access_token,
        username=user['username']
    )


@app.post("/api/auth/logout")
async def logout(
    request: Request,
    response: Response,
    db: SQLSession = Depends(get_db_session)
):
    """Logout user and revoke session in database."""
    # Get token from cookie
    token = request.cookies.get("access_token")

    if token and token.startswith("Bearer "):
        token = token[7:]  # Remove "Bearer " prefix
        # Revoke session in database
        secure_revoke_session(token, db)

    # Clear cookie
    response.delete_cookie("access_token")

    user = _get_request_user(request)
    actor = user.get("username") if user else "unknown"
    audit_logger.log(
        actor=actor,
        action="logout",
        resource="auth/session",
        outcome="success",
    )

    return {"message": "Logged out successfully"}


# ============================================================================
# API Endpoints
# ============================================================================

@app.get("/api/auth/me")
@require_auth_db(redirect_to_login=False)
@api_rate_limit()
async def get_current_user_info(request: Request):
    """Get current authenticated user info."""
    return _get_request_user(request)


# ============================================================================
# Admin Routes (Protected)
# ============================================================================

@app.get("/admin/rag", response_class=HTMLResponse)
@require_admin_db()
async def admin_rag_page(request: Request):
    """RAG management admin page (protected)"""
    # Get user from request state (set by require_auth decorator)
    user = _get_request_user(request)

    # Get list of domains for local RAG selection
    domains_response = await list_domains()
    domain_names = [d['domain_id'] for d in domains_response.get('domains', [])]

    # Get RAG stats
    rag_response = await get_rag_stats()

    return templates.TemplateResponse(
        request,
        "admin_rag.html",
        {
            "request": request,
            "user": user,
            "domains": domain_names,
            "global_documents": rag_response.get('global_documents', 0),
            "local_documents": rag_response.get('local_documents', 0),
            "total_documents": rag_response.get('total_documents', 0)
        }
    )


@app.get("/api/admin/rag/documents")
@require_admin_db()
@api_rate_limit()
async def list_rag_documents(request: Request, source_filter: Optional[str] = None):
    """
    List all RAG documents from centralized RAG system (API endpoint)

    Args:
        source_filter: Optional filter - 'user', 'system', or None for all
    """
    if not dual_rag:
        logger.warning("[RAG Documents] DualRAG not initialized")
        return {
            "documents": [],
            "total_documents": 0,
            "global_documents": 0,
            "local_documents": 0
        }

    try:
        all_documents = []

        # Get global documents from centralized RAG
        logger.info(f"[RAG Documents] Fetching from global RAG: {len(dual_rag.global_rag._documents)} documents")
        for doc_id, doc in dual_rag.global_rag._documents.items():
            # Apply source filter if specified
            doc_source = doc.metadata.get('source', 'unknown')
            if source_filter and doc_source != source_filter:
                continue

            all_documents.append({
                'doc_id': doc_id,
                'content': doc.content[:500] + '...' if len(doc.content) > 500 else doc.content,  # Truncate for UI
                'full_content': doc.content,
                'metadata': doc.metadata,
                'type': 'global',
                'domain': None,
                'source': 'centralized_rag'
            })

        # Get local documents from centralized RAG
        for domain_id, local_rag in dual_rag.local_rags.items():
            logger.info(f"[RAG Documents] Fetching from domain '{domain_id}': {len(local_rag._documents)} documents")
            for doc_id, doc in local_rag._documents.items():
                # Apply source filter if specified
                doc_source = doc.metadata.get('source', 'unknown')
                if source_filter and doc_source != source_filter:
                    continue

                all_documents.append({
                    'doc_id': doc_id,
                    'content': doc.content[:500] + '...' if len(doc.content) > 500 else doc.content,  # Truncate for UI
                    'full_content': doc.content,
                    'metadata': doc.metadata,
                    'type': 'local',
                    'domain': domain_id,
                    'source': 'centralized_rag'
                })

        filter_msg = f" (filtered by source={source_filter})" if source_filter else ""
        logger.info(f"[RAG Documents] Returning {len(all_documents)} total documents{filter_msg}")

        return {
            "documents": all_documents,
            "total_documents": len(all_documents),
            "global_documents": len(dual_rag.global_rag._documents),
            "local_documents": sum(len(rag._documents) for rag in dual_rag.local_rags.values())
        }

    except Exception as e:
        logger.error(f"[RAG Documents] Error fetching documents: {e}", exc_info=True)
        return {
            "documents": [],
            "total_documents": 0,
            "global_documents": 0,
            "local_documents": 0,
            "error": str(e)
        }


@app.post("/api/admin/rag/upload")
@require_admin_db()
@upload_rate_limit()
async def upload_rag_document(
    request: Request,
    file: UploadFile = File(...),
    rag_type: str = Form(...),
    domain: Optional[str] = Form(None)
):
    """
    Upload a document to RAG with disk persistence and ChromaDB integration.

    Supports: TXT, PDF, DOCX, MD, CSV, XLSX files
    """
    from mdsa.config.platform_detector import detect_platform_kb_path, create_rag_subdirectories
    from mdsa.utils.file_extractors import extract_text_from_file, is_supported_file
    import aiofiles
    import uuid
    from datetime import datetime

    try:
        # Validate file type
        if not is_supported_file(file.filename):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type. Supported: TXT, PDF, DOCX, MD, CSV, XLSX"
            )

        # Validate RAG type
        if rag_type not in ['global', 'local']:
            raise HTTPException(status_code=400, detail="rag_type must be 'global' or 'local'")

        # Validate domain for local RAG
        if rag_type == 'local' and not domain:
            raise HTTPException(status_code=400, detail="domain is required for local RAG")

        # Read file content
        file_content = await file.read()

        # Extract text from file
        text_content = extract_text_from_file(file_content, file.filename)
        if not text_content:
            raise HTTPException(
                status_code=400,
                detail=f"Could not extract text from {file.filename}"
            )

        # Detect knowledge base path
        kb_path = detect_platform_kb_path()
        create_rag_subdirectories(kb_path)

        # Determine save directory
        if rag_type == 'global':
            save_dir = kb_path / 'global'
        else:
            save_dir = kb_path / 'local' / domain
        save_dir.mkdir(parents=True, exist_ok=True)

        # Generate unique filename to avoid collisions
        file_stem = Path(file.filename).stem
        file_ext = Path(file.filename).suffix
        unique_filename = f"{file_stem}_{uuid.uuid4().hex[:8]}{file_ext}"
        file_path = save_dir / unique_filename

        # Save file to disk
        async with aiofiles.open(file_path, 'wb') as f:
            await f.write(file_content)

        # Prepare metadata
        metadata = {
            'source': 'user',  # Tag user uploads vs system documents
            'filename': file.filename,
            'original_filename': file.filename,
            'saved_filename': unique_filename,
            'file_path': str(file_path),
            'file_size': len(file_content),
            'file_type': file_ext,
            'upload_time': datetime.now().isoformat(),
            'rag_type': rag_type
        }

        if rag_type == 'local':
            metadata['domain'] = domain

        # Add to RAG system (with ChromaDB persistence)
        if rag_type == 'global':
            doc_id = dual_rag.add_to_global(
                content=text_content,
                metadata=metadata,
                tags=[file_ext.replace('.', '')]
            )
        else:
            # Ensure domain is registered
            if domain not in dual_rag.local_rags:
                dual_rag.register_domain(domain)

            doc_id = dual_rag.add_to_local(
                domain_id=domain,
                content=text_content,
                metadata=metadata
            )

        logger.info(
            f"[RAG Upload] {rag_type.upper()} document uploaded: {file.filename} "
            f"-> {doc_id} (saved to {file_path})"
        )

        return {
            "success": True,
            "doc_id": doc_id,
            "filename": file.filename,
            "saved_as": unique_filename,
            "file_path": str(file_path),
            "rag_type": rag_type,
            "domain": domain if rag_type == 'local' else None,
            "text_length": len(text_content),
            "persisted_to_chromadb": dual_rag.chroma_client is not None
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[RAG Upload] Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")


class DeleteDocumentRequest(BaseModel):
    """Delete document request model"""
    type: str  # 'global' or 'local'
    domain: Optional[str] = None


@app.delete("/api/admin/rag/document/{doc_id}")
@require_admin_db()
async def delete_rag_document(request: Request, doc_id: str, delete_request: DeleteDocumentRequest):
    """Delete a document from RAG"""
    from mdsa.core.app_registry import get_registry
    import requests

    registry = get_registry()
    apps = registry.list_apps()

    if not apps:
        raise HTTPException(status_code=400, detail="No MDSA applications registered")

    # Try to delete from all apps (in case document exists in multiple)
    deleted = False
    for app in apps:
        try:
            delete_url = f"{app['endpoint']}/api/rag/document/{doc_id}"

            response = requests.delete(
                delete_url,
                json=delete_request.dict(),
                timeout=5
            )

            if response.status_code == 200:
                deleted = True

        except Exception as e:
            print(f"[WARN] Error deleting from {app['name']}: {e}")
            continue

    if deleted:
        return {"message": "Document deleted successfully"}
    else:
        raise HTTPException(status_code=404, detail="Document not found or could not be deleted")


@app.get("/admin/models", response_class=HTMLResponse)
@require_admin_db()
async def admin_models_page(request: Request):
    """Model configuration admin page (protected)"""
    user = _get_request_user(request)

    # Get current configuration
    config_path = Path(__file__).parent.parent.parent / "config" / "mdsa_config.json"

    # Default config
    config = {
        "reasoning_model": app_config.orchestrator.reasoning_model,
        "complexity_threshold": app_config.orchestrator.complexity_threshold,
        "enable_reasoning": True
    }

    # Load existing config if available
    if config_path.exists():
        try:
            with open(config_path, 'r') as f:
                saved_config = json.load(f)
                config.update(saved_config.get('orchestration', {}))
        except Exception as e:
            print(f"[WARN] Error loading config: {e}")

    # Get list of domains
    domains_response = await list_domains()
    domains_list = domains_response.get('domains', [])

    return templates.TemplateResponse(
        request,
        "admin_models.html",
        {
            "request": request,
            "user": user,
            "config": config,
            "domains": domains_list
        }
    )


class ModelConfigRequest(BaseModel):
    """Model configuration request"""
    orchestration: Dict[str, Any]
    domain_models: Dict[str, str]


@app.post("/api/admin/models/config")
@require_admin_db()
async def save_model_config(request: Request, config_request: ModelConfigRequest):
    """Save model configuration to file"""
    config_dir = Path(__file__).parent.parent.parent / "config"
    config_dir.mkdir(exist_ok=True)

    config_path = config_dir / "mdsa_config.json"

    # Load existing config or create new
    if config_path.exists():
        with open(config_path, 'r') as f:
            config = json.load(f)
    else:
        config = {}

    # Update orchestration settings
    config['orchestration'] = config_request.orchestration

    # Update domain models
    if 'domain_models' not in config:
        config['domain_models'] = {}
    config['domain_models'].update(config_request.domain_models)

    # Save to file
    with open(config_path, 'w') as f:
        json.dump(config, f, indent=2)

    return {
        "message": "Configuration saved successfully",
        "config_path": str(config_path)
    }


@app.post("/api/admin/models/config/reset")
@require_admin_db()
async def reset_model_config(request: Request):
    """Reset model configuration to defaults"""
    config_dir = Path(__file__).parent.parent.parent / "config"
    config_path = config_dir / "mdsa_config.json"

    # Default configuration
    default_config = {
        "orchestration": {
            "orchestrator_model": app_config.orchestrator.orchestrator_model,
            "reasoning_model": app_config.orchestrator.reasoning_model,
            "complexity_threshold": app_config.orchestrator.complexity_threshold,
            "enable_reasoning": True
        },
        "domain_models": {}
    }

    # Save default config
    config_dir.mkdir(exist_ok=True)
    with open(config_path, 'w') as f:
        json.dump(default_config, f, indent=2)

    return {
        "message": "Configuration reset to defaults",
        "config": default_config
    }


@app.post("/api/admin/reload-config")
@require_admin_db()
async def reload_configuration(request: Request):
    """Reload configuration from mdsa_config.json without restarting"""
    global mdsa_orchestrator, domain_registry

    try:
        # Path to config file
        config_path = Path(__file__).parent.parent.parent / "config" / "mdsa_config.json"

        if not config_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Configuration file not found: {config_path}"
            )

        # Load config file
        with open(config_path, 'r') as f:
            config = json.load(f)

        # Reload domains in orchestrator
        if mdsa_orchestrator:
            # Clear existing domains
            mdsa_orchestrator.domains.clear()
            mdsa_orchestrator.router.domains.clear()

            # Register domains from config
            domains = config.get('domains', [])
            for domain in domains:
                if domain.get('enabled', True):
                    mdsa_orchestrator.register_domain(
                        name=domain['domain_id'],
                        description=domain.get('description', ''),
                        keywords=domain.get('keywords', [])
                    )

            logger.info(f"[Config Reload] Reloaded {len(domains)} domains from configuration")

            return {
                "success": True,
                "message": f"Configuration reloaded successfully",
                "domains_loaded": len(domains),
                "config_path": str(config_path)
            }
        else:
            raise HTTPException(
                status_code=503,
                detail="Orchestrator not initialized"
            )

    except json.JSONDecodeError as e:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid JSON in configuration file: {str(e)}"
        )
    except Exception as e:
        logger.error(f"[Config Reload] Error: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to reload configuration: {str(e)}"
        )


@app.post("/api/admin/generate-demo-data")
@require_admin_db()
async def generate_demo_data(request: Request):
    """Generate sample query history for chart visualization"""
    global request_history
    import random
    from datetime import datetime, timedelta
    from mdsa.core.app_registry import get_registry

    try:
        # Clear existing history
        request_history.clear()

        # Dynamically get domains from registered apps
        domains = []
        try:
            registry = get_registry()
            apps = registry.list_apps()
            for app in apps:
                try:
                    response = requests.get(f"{app['endpoint']}/api/domains", timeout=2)
                    if response.status_code == 200:
                        data = response.json()
                        domains_data = data.get('domains', [])
                        if isinstance(domains_data, list):
                            domains.extend([d.get('domain_id', 'unknown') for d in domains_data if d.get('domain_id')])
                        elif isinstance(domains_data, dict):
                            inner = domains_data.get('domains', domains_data)
                            if isinstance(inner, dict):
                                domains.extend(list(inner.keys()))
                except Exception:
                    continue
        except Exception:
            pass

        # Fallback to generic domains if none found
        if not domains:
            domains = ['general', 'support', 'technical', 'analytics', 'custom']

        # Generate 30 sample requests over the past 24 hours
        now = datetime.now()
        for i in range(30):
            timestamp = now - timedelta(hours=random.randint(0, 24))

            sample_entry = {
                "timestamp": timestamp.isoformat(),
                "query": f"Sample query {i+1}",
                "domain": random.choice(domains),
                "status": "success" if random.random() > 0.1 else "failed",
                "latency_ms": random.uniform(50, 250),
                "response_preview": f"This is a sample response for query {i+1}..."
            }

            request_history.append(sample_entry)

        # Sort by timestamp
        request_history.sort(key=lambda x: x['timestamp'])

        logger.info(f"[Demo Data] Generated {len(request_history)} sample requests")

        return {
            "success": True,
            "generated": len(request_history),
            "message": f"Generated {len(request_history)} sample queries for visualization"
        }

    except Exception as e:
        logger.error(f"[Demo Data] Error: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate demo data: {str(e)}"
        )


@app.get("/admin/tools", response_class=HTMLResponse)
@require_admin_db()
async def admin_tools_page(request: Request):
    """Tool management admin page (protected)"""
    user = _get_request_user(request)

    return templates.TemplateResponse(
        request,
        "admin_tools.html",
        {
            "request": request,
            "user": user
        }
    )


class ToolCreateRequest(BaseModel):
    """Tool creation/update request"""
    name: str
    type: str
    endpoint: str
    api_key: str
    description: Optional[str] = ""
    params: Optional[Dict[str, Any]] = {}
    enabled: bool = True


class ToolToggleRequest(BaseModel):
    """Tool toggle request"""
    enabled: bool


@app.get("/api/admin/tools")
@require_admin_db()
@api_rate_limit()
async def list_tools_api(request: Request):
    """List all tools from local manager AND registered apps (dynamic aggregation)"""
    from mdsa.tools import get_tool_manager
    from mdsa.core.app_registry import get_registry

    all_tools = []
    seen_tool_ids = set()

    # PRIORITY 1: Get tools from local ToolManager
    try:
        tool_manager = get_tool_manager()
        local_tools = tool_manager.list_tools()
        for tool in local_tools:
            tool_dict = tool.to_dict(include_key=False)
            tool_dict['source'] = 'dashboard'
            tool_dict['app_name'] = 'MDSA Dashboard'
            all_tools.append(tool_dict)
            seen_tool_ids.add(tool.id)
    except Exception as e:
        print(f"[TOOLS] Error loading local tools: {e}")

    # PRIORITY 2: Fetch tools from registered apps (DYNAMIC)
    try:
        registry = get_registry()
        apps = registry.list_apps()

        for app in apps:
            try:
                tools_url = f"{app['endpoint']}/api/tools"
                response = requests.get(tools_url, timeout=2)
                if response.status_code == 200:
                    data = response.json()
                    app_tools = data.get('tools', [])
                    for tool in app_tools:
                        tool_id = tool.get('id', tool.get('tool_id', tool.get('name', '')))
                        if tool_id and tool_id not in seen_tool_ids:
                            seen_tool_ids.add(tool_id)
                            tool['source'] = 'registered_app'
                            tool['app_name'] = app.get('name', 'Unknown App')
                            tool['app_id'] = app.get('app_id', '')
                            all_tools.append(tool)
            except requests.exceptions.ConnectionError:
                continue  # App not running
            except requests.exceptions.Timeout:
                continue
            except Exception as e:
                print(f"[TOOLS] Error fetching from {app.get('name', 'unknown')}: {e}")
                continue
    except Exception as e:
        print(f"[TOOLS] Error accessing registry: {e}")

    return {
        "tools": all_tools,
        "count": len(all_tools)
    }


@app.post("/api/admin/tools")
@require_admin_db()
async def create_tool(request: Request, tool_request: ToolCreateRequest):
    """Create a new tool"""
    from mdsa.tools import get_tool_manager

    tool_manager = get_tool_manager()

    tool = tool_manager.add_tool(
        name=tool_request.name,
        type=tool_request.type,
        endpoint=tool_request.endpoint,
        api_key=tool_request.api_key,
        description=tool_request.description,
        params=tool_request.params,
        enabled=tool_request.enabled
    )

    return {
        "message": "Tool created successfully",
        "tool": tool.to_dict(include_key=False)
    }


@app.put("/api/admin/tools/{tool_id}")
@require_admin_db()
async def update_tool(request: Request, tool_id: str, tool_request: ToolCreateRequest):
    """Update an existing tool"""
    from mdsa.tools import get_tool_manager

    tool_manager = get_tool_manager()

    try:
        tool = tool_manager.update_tool(
            tool_id=tool_id,
            name=tool_request.name,
            type=tool_request.type,
            endpoint=tool_request.endpoint,
            api_key=tool_request.api_key if tool_request.api_key != '••••••••••••' else None,
            description=tool_request.description,
            params=tool_request.params,
            enabled=tool_request.enabled
        )

        return {
            "message": "Tool updated successfully",
            "tool": tool.to_dict(include_key=False)
        }
    except KeyError:
        raise HTTPException(status_code=404, detail="Tool not found")


@app.delete("/api/admin/tools/{tool_id}")
@require_admin_db()
async def delete_tool(request: Request, tool_id: str):
    """Delete a tool"""
    from mdsa.tools import get_tool_manager

    tool_manager = get_tool_manager()

    if tool_manager.delete_tool(tool_id):
        return {"message": "Tool deleted successfully"}
    else:
        raise HTTPException(status_code=404, detail="Tool not found")


@app.post("/api/admin/tools/{tool_id}/toggle")
@require_admin_db()
async def toggle_tool(request: Request, tool_id: str, toggle_request: ToolToggleRequest):
    """Enable or disable a tool"""
    from mdsa.tools import get_tool_manager

    tool_manager = get_tool_manager()

    try:
        tool = tool_manager.toggle_tool(tool_id, toggle_request.enabled)
        return {
            "message": f"Tool {'enabled' if toggle_request.enabled else 'disabled'} successfully",
            "tool": tool.to_dict(include_key=False)
        }
    except KeyError:
        raise HTTPException(status_code=404, detail="Tool not found")


@app.post("/api/admin/tools/{tool_id}/test")
@require_admin_db()
async def test_tool(request: Request, tool_id: str):
    """
    Test a tool by executing it with test parameters.
    For Weather API: tests with city="London"
    """
    import requests
    import os
    from pathlib import Path

    try:
        # Load tool configuration
        config_path = Path(__file__).parent.parent.parent / "config" / "mdsa_config.json"
        with open(config_path, 'r') as f:
            config = json.load(f)

        # Find the tool
        tool = None
        for t in config.get('tools', []):
            if t.get('tool_id') == tool_id:
                tool = t
                break

        if not tool:
            raise HTTPException(status_code=404, detail=f"Tool '{tool_id}' not found")

        if not tool.get('enabled', False):
            raise HTTPException(status_code=400, detail=f"Tool '{tool_id}' is disabled. Enable it first.")

        # Get API key from environment
        api_key = None
        if tool.get('requires_api_key', False):
            api_key_var = tool.get('api_key_env_var')
            if api_key_var:
                api_key = os.environ.get(api_key_var)
                if not api_key:
                    raise HTTPException(
                        status_code=400,
                        detail=f"API key not found. Set environment variable: {api_key_var}"
                    )

        # Build request parameters
        params = tool.get('params', {}).copy()
        params.update(tool.get('test_params', {}))
        if api_key:
            params['appid'] = api_key

        # Make API request
        endpoint = tool.get('endpoint')
        method = tool.get('method', 'GET').upper()

        if method == 'GET':
            response = requests.get(endpoint, params=params, timeout=10)
        else:
            response = requests.post(endpoint, json=params, timeout=10)

        # Return results
        return {
            "success": response.status_code == 200,
            "status_code": response.status_code,
            "tool_id": tool_id,
            "tool_name": tool.get('name'),
            "endpoint": endpoint,
            "params_used": {k: v for k, v in params.items() if k != 'appid'},  # Hide API key
            "response": response.json() if response.status_code == 200 else response.text,
            "message": "Tool test successful!" if response.status_code == 200 else f"API returned status {response.status_code}"
        }

    except requests.exceptions.RequestException as e:
        return {
            "success": False,
            "error": f"Network error: {str(e)}",
            "message": "Failed to connect to API endpoint"
        }
    except Exception as e:
        logger.error(f"Tool test error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# API Routes
# ============================================================================

@app.get("/api/health")
@api_rate_limit()
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "version": __version__,
        "components": {
            "orchestrator": mdsa_orchestrator is not None,
            "domain_registry": domain_registry is not None,
            "model_loader": False,  # Not exposed by orchestrator
            "dual_rag": False  # Not exposed by orchestrator
        }
    }


@app.get("/api/apps", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def list_registered_apps():
    """List all registered MDSA applications"""
    from mdsa.core.app_registry import get_registry

    registry = get_registry()
    apps = registry.list_apps()

    # Check health status of each app
    apps_with_status = []
    for app in apps:
        health_status = registry.check_health(app['app_id'])
        app_info = {
            **app,
            'health_status': health_status['status'],
            'response_time_ms': health_status.get('response_time_ms', 0)
        }
        apps_with_status.append(app_info)

    return {
        "apps": apps_with_status,
        "count": len(apps_with_status)
    }


@app.get("/api/domains", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def list_domains():
    """List domains - prioritize running apps, then orchestrator, then config"""
    from pathlib import Path
    import json
    import requests
    from mdsa.core.app_registry import get_registry
    global mdsa_orchestrator

    all_domains = []
    seen_domain_ids = set()

    # PRIORITY 1: Fetch domains from registered RUNNING apps (truly dynamic)
    try:
        registry = get_registry()
        apps = registry.list_apps()
        for app in apps:
            try:
                domains_url = f"{app['endpoint']}/api/domains"
                response = requests.get(domains_url, timeout=2)
                if response.status_code == 200:
                    data = response.json()
                    domains_data = data.get('domains', [])

                    # Handle LIST format: {"domains": [{"domain_id": "x", ...}, ...]}
                    if isinstance(domains_data, list):
                        for domain in domains_data:
                            domain_id = domain.get('domain_id')
                            if domain_id and domain_id not in seen_domain_ids:
                                seen_domain_ids.add(domain_id)
                                all_domains.append({
                                    "domain_id": domain_id,
                                    "name": domain.get('name', domain.get('display_name', domain_id.replace('_', ' ').title())),
                                    "description": domain.get('description', ''),
                                    "model": domain.get('model', domain.get('model_name', '')),
                                    "keywords": domain.get('keywords', []),
                                    "enabled": domain.get('enabled', True),
                                    "rag_enabled": domain.get('rag_enabled', domain.get('has_local_kb', False)),
                                    "app_name": app['name'],
                                    "app_id": app['app_id'],
                                    "source": "running_app"
                                })

                    # Handle DICT format: {"domains": {"domain_id": {...}, ...}}
                    # Also handles nested: {"domains": {"domains": {...}, "available_models": [...]}}
                    elif isinstance(domains_data, dict):
                        # Check if it's a nested structure with 'domains' inside
                        inner_domains = domains_data.get('domains', domains_data)
                        if isinstance(inner_domains, dict):
                            for domain_id, domain_config in inner_domains.items():
                                # Skip non-domain keys like 'available_models', 'configured_domains'
                                if domain_id in ('available_models', 'configured_domains', 'count'):
                                    continue
                                if not isinstance(domain_config, dict):
                                    continue
                                if domain_id not in seen_domain_ids:
                                    seen_domain_ids.add(domain_id)
                                    all_domains.append({
                                        "domain_id": domain_id,
                                        "name": domain_config.get('display_name', domain_config.get('name', domain_id.replace('_', ' ').title())),
                                        "description": domain_config.get('description', ''),
                                        "model": domain_config.get('model', domain_config.get('model_name', '')),
                                        "keywords": domain_config.get('keywords', []),
                                        "enabled": domain_config.get('enabled', True),
                                        "rag_enabled": domain_config.get('rag_enabled', domain_config.get('has_local_kb', False)),
                                        "app_name": app['name'],
                                        "app_id": app['app_id'],
                                        "source": "running_app"
                                    })

                    if all_domains:
                        logger.info(f"[API] Loaded {len(all_domains)} domains from {app['name']}")
            except requests.exceptions.ConnectionError:
                continue  # App not running, silently skip
            except requests.exceptions.Timeout:
                continue
            except Exception as e:
                logger.debug(f"[API] Error fetching domains from {app.get('name', 'unknown')}: {e}")
                continue
    except Exception as e:
        logger.debug(f"[API] Error in domain discovery: {e}")

    # PRIORITY 2: Get domains from local orchestrator (if any registered)
    if not all_domains and mdsa_orchestrator and hasattr(mdsa_orchestrator, 'domains') and mdsa_orchestrator.domains:
        for domain_id, domain_config in mdsa_orchestrator.domains.items():
            if domain_id not in seen_domain_ids:
                seen_domain_ids.add(domain_id)
                if hasattr(domain_config, 'name'):
                    all_domains.append({
                        "domain_id": domain_id,
                        "name": getattr(domain_config, 'name', domain_id.replace('_', ' ').title()),
                        "description": getattr(domain_config, 'description', ''),
                        "model": getattr(domain_config, 'model_name', ''),
                        "keywords": getattr(domain_config, 'keywords', []),
                        "enabled": True,
                        "rag_enabled": getattr(domain_config, 'use_rag', False),
                        "app_name": "MDSA Orchestrator",
                        "app_id": "orchestrator",
                        "source": "orchestrator"
                    })
                else:
                    all_domains.append({
                        "domain_id": domain_id,
                        "name": domain_config.get('name', domain_id.replace('_', ' ').title()),
                        "description": domain_config.get('description', ''),
                        "model": domain_config.get('model_name', ''),
                        "keywords": domain_config.get('keywords', []),
                        "enabled": True,
                        "rag_enabled": domain_config.get('use_rag', False),
                        "app_name": "MDSA Orchestrator",
                        "app_id": "orchestrator",
                        "source": "orchestrator"
                    })
        logger.info(f"[API] Loaded {len(all_domains)} domains from orchestrator")

    # PRIORITY 3 (FALLBACK): Load from config file only if nothing else available
    if not all_domains:
        config_path = Path(__file__).parent.parent.parent / "config" / "mdsa_config.json"
        if config_path.exists():
            try:
                with open(config_path, 'r') as f:
                    config = json.load(f)
                    configured_domains = config.get('domains', [])

                    for domain in configured_domains:
                        all_domains.append({
                            "domain_id": domain.get('domain_id'),
                            "name": domain.get('name'),
                            "description": domain.get('description', ''),
                            "model": domain.get('model', ''),
                            "keywords": domain.get('keywords', []),
                            "enabled": domain.get('enabled', True),
                            "rag_enabled": domain.get('rag_enabled', False),
                            "app_name": "MDSA Config",
                            "app_id": "config",
                            "source": "static_fallback"
                        })
                    logger.info(f"[API] Loaded {len(all_domains)} domains from config (fallback)")
            except Exception as e:
                logger.error(f"[API] Error loading domains from config: {e}")

    return {"domains": all_domains, "count": len(all_domains)}


@app.get("/api/agents")
@require_auth_db(redirect_to_login=False)
@api_rate_limit()
async def list_agents(request: Request):
    """List loaded agent declarations."""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")

    agents = mdsa_orchestrator.get_registered_agents()
    return {"agents": agents, "count": len(agents)}


@app.post("/api/admin/agents/load")
@require_admin_db()
@api_rate_limit()
async def load_agents(request: Request, payload: AgentDeclarationLoadRequest):
    """Load agent declarations from a YAML or JSON file path."""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")

    try:
        loaded = mdsa_orchestrator.load_agent_declarations(payload.file_path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Declaration file not found")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to load declarations: {exc}")

    user = _get_request_user(request)
    actor = user.get("username") if user else "unknown"
    audit_logger.log(
        actor=actor,
        action="agents_load",
        resource="agents/declarations",
        outcome="success",
        details={"file_path": payload.file_path, "loaded_count": loaded},
    )

    return {
        "status": "loaded",
        "count": loaded,
        "agents": mdsa_orchestrator.get_registered_agents(),
    }


@app.get("/api/mcp/health")
@require_auth_db(redirect_to_login=False)
@api_rate_limit()
async def mcp_health(request: Request):
    """Get heartbeat status for all registered MCP connectors."""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")
    health = mdsa_orchestrator.get_mcp_health()
    return {"connectors": health, "count": len(health)}


@app.post("/api/admin/mcp/register")
@require_admin_db()
@api_rate_limit()
async def register_mcp(request: Request, payload: MCPRegisterRequest):
    """Register an MCP connector in runtime registry."""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")

    mdsa_orchestrator.register_mcp_connector(
        name=payload.name,
        endpoint=payload.endpoint,
        transport=payload.transport,
        auth_type=payload.auth_type,
        timeout_seconds=payload.timeout_seconds,
        metadata=payload.metadata or {},
    )

    user = _get_request_user(request)
    actor = user.get("username") if user else "unknown"
    audit_logger.log(
        actor=actor,
        action="mcp_register",
        resource="mcp/connectors",
        outcome="success",
        details={"name": payload.name, "endpoint": payload.endpoint},
    )

    return {"status": "registered", "name": payload.name}


@app.get("/api/models", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def list_models():
    """List all loaded models from all MDSA apps"""
    from mdsa.core.app_registry import get_registry
    from pathlib import Path
    import requests

    registry = get_registry()
    apps = registry.list_apps()

    all_models = []
    seen_models = {}

    # PRIORITY 1: Fetch models from each registered app's /api/models endpoint
    for app in apps:
        try:
            models_url = f"{app['endpoint']}/api/models"
            response = requests.get(models_url, timeout=2)
            if response.status_code == 200:
                data = response.json()
                models = data.get('models', [])
                for model in models:
                    model_name = model.get('model_name', model.get('model', 'unknown'))
                    if model_name and model_name not in seen_models:
                        seen_models[model_name] = {
                            "model_name": model_name,
                            "device": model.get('device', 'cpu'),
                            "domain": model.get('domain', ''),
                            "domains_using": model.get('domains_using', [model.get('domain', '')]),
                            "apps_using": [app['name']],
                            "status": model.get('status', 'active')
                        }
                    elif model_name:
                        seen_models[model_name]['apps_using'].append(app['name'])
                        if model.get('domain'):
                            seen_models[model_name]['domains_using'].append(model.get('domain'))
        except requests.exceptions.ConnectionError:
            pass  # Silently skip - app not running
        except requests.exceptions.Timeout:
            pass
        except Exception:
            pass

    # PRIORITY 2: Extract models from domains endpoint if /api/models fails
    if not seen_models:
        for app in apps:
            try:
                domains_url = f"{app['endpoint']}/api/domains"
                response = requests.get(domains_url, timeout=2)
                if response.status_code == 200:
                    data = response.json()
                    domains_data = data.get('domains', {})

                    # Handle nested dict format from Investment Platform
                    if isinstance(domains_data, dict):
                        inner_domains = domains_data.get('domains', domains_data)
                        if isinstance(inner_domains, dict):
                            for domain_id, config in inner_domains.items():
                                if not isinstance(config, dict):
                                    continue
                                model_name = config.get('model', config.get('model_name', ''))
                                if model_name and model_name not in seen_models:
                                    seen_models[model_name] = {
                                        "model_name": model_name,
                                        "device": config.get('device', 'cpu'),
                                        "domain": domain_id,
                                        "domains_using": [domain_id],
                                        "apps_using": [app['name']],
                                        "status": "active"
                                    }
                                elif model_name:
                                    seen_models[model_name]['domains_using'].append(domain_id)
                    # Handle list format
                    elif isinstance(domains_data, list):
                        for domain in domains_data:
                            model_name = domain.get('model', domain.get('model_name', ''))
                            domain_id = domain.get('domain_id', '')
                            if model_name and model_name not in seen_models:
                                seen_models[model_name] = {
                                    "model_name": model_name,
                                    "device": domain.get('device', 'cpu'),
                                    "domain": domain_id,
                                    "domains_using": [domain_id],
                                    "apps_using": [app['name']],
                                    "status": "active"
                                }
                            elif model_name:
                                seen_models[model_name]['domains_using'].append(domain_id)
            except Exception:
                continue

    all_models = list(seen_models.values())

    # PRIORITY 3: Fallback to local orchestrator if no apps registered
    if not all_models and mdsa_orchestrator and hasattr(mdsa_orchestrator, 'domains') and mdsa_orchestrator.domains:
        seen_local = set()
        for domain_id, config in mdsa_orchestrator.domains.items():
            if hasattr(config, 'model_name'):
                model_name = getattr(config, 'model_name', 'unknown')
            else:
                model_name = config.get('model_name', config.get('model', 'unknown'))
            if model_name not in seen_local:
                seen_local.add(model_name)
                all_models.append({
                    "model_name": model_name,
                    "device": config.get('device', 'cpu') if isinstance(config, dict) else 'cpu',
                    "domains_using": [d for d, c in mdsa_orchestrator.domains.items()
                                     if (c.get('model_name') if isinstance(c, dict) else getattr(c, 'model_name', '')) == model_name],
                    "apps_using": ["Local Dashboard"],
                    "status": "active"
                })

    # PRIORITY 4: Fallback to config file
    if not all_models:
        config_path = Path(__file__).parent.parent.parent / "config" / "mdsa_config.json"
        if config_path.exists():
            try:
                with open(config_path, 'r') as f:
                    config = json.load(f)
                    seen_config = set()
                    for domain in config.get('domains', []):
                        model_name = domain.get('model', '')
                        if model_name and model_name not in seen_config:
                            seen_config.add(model_name)
                            all_models.append({
                                "model_name": model_name,
                                "device": "cpu",
                                "domains_using": [domain.get('domain_id', '')],
                                "apps_using": ["MDSA Config"],
                                "status": "configured"
                            })
            except Exception:
                pass

    return {
        "models": all_models,
        "count": len(all_models)
    }


@app.get("/api/rag", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def get_rag_stats():
    """Get RAG statistics - prioritize dashboard's own RAG, then registered apps"""
    global dual_rag

    # PRIMARY: Get dashboard's own RAG stats
    dashboard_global_docs = 0
    dashboard_local_docs = 0

    if dual_rag:
        try:
            if dual_rag.global_rag and hasattr(dual_rag.global_rag, '_documents'):
                dashboard_global_docs = len(dual_rag.global_rag._documents)
            if dual_rag.local_rags:
                dashboard_local_docs = sum(
                    len(rag._documents) for rag in dual_rag.local_rags.values()
                    if hasattr(rag, '_documents')
                )
        except Exception as e:
            print(f"[WARN] Error getting dashboard RAG stats: {e}")

    # If dashboard has documents, return those
    if dashboard_global_docs > 0 or dashboard_local_docs > 0:
        return {
            "global_documents": dashboard_global_docs,
            "local_documents": dashboard_local_docs,
            "total_documents": dashboard_global_docs + dashboard_local_docs,
            "domains_with_rag": [],
            "rag_enabled": True,
            "source": "dashboard"
        }

    # FALLBACK: Try to fetch from registered apps
    from mdsa.core.app_registry import get_registry
    import requests

    registry = get_registry()
    apps = registry.list_apps()

    total_global_docs = 0
    total_local_docs = 0
    domains_with_rag = []

    for app in apps:
        try:
            metrics_url = f"{app['endpoint']}/api/metrics"
            response = requests.get(metrics_url, timeout=2)
            if response.status_code == 200:
                data = response.json()
                rag_info = data.get('rag', {})
                total_global_docs += rag_info.get('global_documents', 0)
                total_local_docs += rag_info.get('local_documents', 0)
        except requests.exceptions.ConnectionError:
            # Silently skip - app not running
            continue
        except Exception:
            continue

    return {
        "global_documents": total_global_docs,
        "local_documents": total_local_docs,
        "total_documents": total_global_docs + total_local_docs,
        "domains_with_rag": domains_with_rag,
        "rag_enabled": total_global_docs > 0 or total_local_docs > 0,
        "source": "registered_apps" if total_global_docs > 0 else "none"
    }


# ============================================================================
# CENTRALIZED RAG API ENDPOINTS (Platform-Agnostic)
# ============================================================================

@app.post("/api/rag/query", dependencies=[Depends(require_document_access)])
@query_rate_limit()
async def query_rag(rag_request: RagQueryRequest):
    """
    Query the centralized RAG system (accessible by all platforms).

    This endpoint allows any registered application to query the shared RAG.
    """
    if not dual_rag:
        raise HTTPException(status_code=503, detail="RAG system not initialized")

    try:
        # Register domain if not exists
        domain_id = rag_request.domain_id
        if domain_id not in dual_rag.local_rags:
            dual_rag.register_domain(domain_id)

        # Query RAG
        results = dual_rag.retrieve(
            query=rag_request.query,
            domain_id=domain_id,
            top_k=rag_request.top_k,
            search_local=rag_request.search_local,
            search_global=rag_request.search_global
        )

        # Convert results to serializable format
        response = {}
        if 'local' in results:
            response['local'] = {
                'documents': [
                    {
                        'doc_id': doc.doc_id,
                        'content': doc.content,
                        'metadata': doc.metadata
                    }
                    for doc in results['local'].documents
                ],
                'scores': results['local'].scores,
                'retrieval_time_ms': results['local'].retrieval_time_ms
            }

        if 'global' in results:
            response['global'] = {
                'documents': [
                    {
                        'doc_id': doc.doc_id,
                        'content': doc.content,
                        'metadata': doc.metadata
                    }
                    for doc in results['global'].documents
                ],
                'scores': results['global'].scores,
                'retrieval_time_ms': results['global'].retrieval_time_ms
            }

        return response

    except Exception as e:
        logger.error(f"[RAG Query] Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/rag/documents/all", dependencies=[Depends(require_admin_access)])
@api_rate_limit()
async def get_all_rag_documents():
    """
    Get all RAG documents from the centralized system.

    Returns all documents from both global and local RAGs.
    """
    if not dual_rag:
        raise HTTPException(status_code=503, detail="RAG system not initialized")

    try:
        all_docs = []

        # Get global documents
        for doc_id, doc in dual_rag.global_rag._documents.items():
            all_docs.append({
                'doc_id': doc_id,
                'content': doc.content,
                'metadata': doc.metadata,
                'type': 'global',
                'domain': None
            })

        # Get local documents
        for domain_id, local_rag in dual_rag.local_rags.items():
            for doc_id, doc in local_rag._documents.items():
                all_docs.append({
                    'doc_id': doc_id,
                    'content': doc.content,
                    'metadata': doc.metadata,
                    'type': 'local',
                    'domain': domain_id
                })

        return {
            'documents': all_docs,
            'count': len(all_docs),
            'global_count': len(dual_rag.global_rag._documents),
            'local_count': sum(len(rag._documents) for rag in dual_rag.local_rags.values())
        }

    except Exception as e:
        logger.error(f"[RAG Documents] Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/rag/stats", dependencies=[Depends(require_service_access)])
@api_rate_limit()
async def get_centralized_rag_stats():
    """
    Get statistics from the centralized RAG system.
    """
    if not dual_rag:
        return {
            'initialized': False,
            'global_documents': 0,
            'local_documents': 0,
            'total_documents': 0,
            'chromadb_enabled': False
        }

    try:
        stats = dual_rag.get_stats()

        return {
            'initialized': True,
            'global_documents': stats['global_rag']['document_count'],
            'local_documents': sum(
                rag_stats['document_count']
                for rag_stats in stats['local_rags'].values()
            ),
            'total_documents': stats['global_rag']['document_count'] + sum(
                rag_stats['document_count']
                for rag_stats in stats['local_rags'].values()
            ),
            'chromadb_enabled': dual_rag.chroma_client is not None,
            'vector_db_path': str(dual_rag.vector_db_path) if dual_rag.vector_db_path else None,
            'domains': list(stats['local_rags'].keys()),
            'detailed_stats': stats
        }
    except Exception as e:
        logger.error(f"[RAG Stats] Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/metrics", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def get_metrics():
    """Get aggregated system metrics from all MDSA apps"""
    from mdsa.core.app_registry import get_registry
    import requests

    registry = get_registry()
    apps = registry.list_apps()

    aggregated_metrics = {
        "total_apps": len(apps),
        "total_domains": 0,
        "total_requests": 0,
        "total_models": 0,
        "rag_documents": 0,
        "apps_detail": []
    }

    # Fetch metrics from each app
    for app in apps:
        try:
            metrics_url = f"{app['endpoint']}/api/metrics"
            response = requests.get(metrics_url, timeout=2)
            if response.status_code == 200:
                data = response.json()

                # Handle different metric structures
                # Medical chatbot returns: {"domains": {"total": 5}, "requests": {"total": 0}, ...}
                domains_count = 0
                if isinstance(data.get('domains'), dict):
                    domains_count = data['domains'].get('total', 0)
                elif isinstance(data.get('domains'), int):
                    domains_count = data.get('domains', 0)

                requests_count = 0
                if isinstance(data.get('requests'), dict):
                    requests_count = data['requests'].get('total', 0)
                elif isinstance(data.get('requests'), int):
                    requests_count = data.get('requests', 0)
                elif isinstance(data.get('total_requests'), int):
                    requests_count = data.get('total_requests', 0)

                rag_docs = 0
                rag_info = data.get('rag', {})
                if isinstance(rag_info, dict):
                    rag_docs = rag_info.get('global_documents', 0) + rag_info.get('local_documents', 0)

                app_metrics = {
                    "app_name": app['name'],
                    "domains": domains_count,
                    "requests": requests_count,
                    "models": data.get('models', {}).get('count', 0) if isinstance(data.get('models'), dict) else 0,
                    "rag_docs": rag_docs
                }
                aggregated_metrics['apps_detail'].append(app_metrics)
                aggregated_metrics['total_domains'] += app_metrics['domains']
                aggregated_metrics['total_requests'] += app_metrics['requests']
                aggregated_metrics['rag_documents'] += app_metrics['rag_docs']
        except requests.exceptions.ConnectionError:
            # Silently skip - app not running (avoid log flooding)
            error_key = f"metrics:{app['endpoint']}"
            if error_key not in _connection_errors_logged:
                logger.debug(f"App not reachable: {app['name']} at {app['endpoint']}")
                _connection_errors_logged.add(error_key)
            continue
        except requests.exceptions.Timeout:
            # Silently skip timeouts
            continue
        except Exception as e:
            # Log other errors only once
            error_key = f"metrics:{app['endpoint']}:{type(e).__name__}"
            if error_key not in _connection_errors_logged:
                logger.warning(f"Failed to fetch metrics from {app['name']}: {e}")
                _connection_errors_logged.add(error_key)
            continue

    # Get unique models count
    models_response = await list_models()
    aggregated_metrics['total_models'] = models_response.get('count', 0)

    # Fallback to local metrics if no apps
    if not apps:
        local_metrics = get_current_metrics()
        aggregated_metrics.update({
            "total_domains": local_metrics['domains']['total'],
            "total_requests": local_metrics['requests']['total'],
            "rag_documents": 0
        })

    return aggregated_metrics


@app.get("/api/requests", dependencies=[Depends(require_admin_access)])
@api_rate_limit()
async def get_requests(limit: int = 100):
    """Get request history"""
    return {
        "requests": request_history[-limit:],
        "total": len(request_history),
        "limit": limit
    }


@app.post("/api/requests/track", dependencies=[Depends(require_service_access)])
async def track_request(tracking_data: TrackedRequest):
    """
    Receive request tracking data from registered applications.

    This endpoint allows external apps (like the medical chatbot) to send
    their request data to the dashboard for centralized monitoring.

    Args:
        tracking_data: Request metadata; invalid values are rejected with 422

    Returns:
        Status confirmation
    """
    request_history.append({
        **tracking_data.model_dump(),
        "timestamp": tracking_data.timestamp.isoformat(),
        "response_preview": tracking_data.response_preview[:100],
    })

    # Limit history size to prevent memory issues
    if len(request_history) > 1000:
        request_history.pop(0)

    logger.debug(f"[Track] Received request from {tracking_data.app_id}: query length={len(tracking_data.query)}")

    return {"status": "tracked", "history_size": len(request_history)}


@app.post("/api/query")
@require_auth_db(redirect_to_login=False)
@query_rate_limit()
async def process_query(request: Request, query_request: QueryRequest):
    """Process a query through MDSA with caching for performance"""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")

    # Check cache for repeated queries
    cache_k = cache_key(query_request.query, query_request.context)
    if cache_k in response_cache:
        cached = dict(response_cache[cache_k])
        metadata = dict(cached.get("metadata", {}))
        cached_domain = cached.get("domain") or metadata.get("domain", "unknown")
        metadata["domain"] = cached_domain
        cached["domain"] = cached_domain
        cached["metadata"] = metadata
        logger.info(f"[Cache Hit] Returning cached response for query: {query_request.query[:50]}...")
        return _without_documents(cached, _get_request_user(request))

    start_time = datetime.now()

    try:
        # Process query
        result = mdsa_orchestrator.process_request(
            query=query_request.query,
            context=query_request.context
        )

        metadata = result.setdefault("metadata", {})
        result_domain = result.get("domain") or metadata.get("domain", "unknown")
        metadata["domain"] = result_domain
        result["domain"] = result_domain

        # Calculate latency
        latency_ms = (datetime.now() - start_time).total_seconds() * 1000

        # Store in history
        history_entry = {
            "timestamp": start_time.isoformat(),
            "query": query_request.query,
            "domain": result_domain,
            "status": result.get('status', 'unknown'),
            "latency_ms": latency_ms,
            "response_preview": result.get('response', '')[:100]
        }
        request_history.append(history_entry)
        if len(request_history) > MAX_HISTORY:
            request_history.pop(0)

        # Cache successful responses
        if result.get('status') == 'success':
            if len(response_cache) >= CACHE_MAX_SIZE:
                # Remove oldest entry (simple FIFO)
                response_cache.pop(next(iter(response_cache)))
            response_cache[cache_k] = result
            logger.debug(f"[Cache] Stored response for query: {query_request.query[:50]}...")

        user = _get_request_user(request)
        actor = user.get("username") if user else "unknown"
        audit_logger.log(
            actor=actor,
            action="query",
            resource="orchestrator/process_request",
            outcome=result.get("status", "unknown"),
            details={
                "domain": result_domain,
                "latency_ms": latency_ms,
                **describe_query(query_request.query),
            },
        )

        return _without_documents(result, user)

    except Exception as e:
        user = _get_request_user(request)
        actor = user.get("username") if user else "unknown"
        audit_logger.log(
            actor=actor,
            action="query",
            resource="orchestrator/process_request",
            outcome="error",
            details={
                "error": str(e),
                **describe_query(query_request.query),
            },
        )
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/visualization-data", dependencies=[Depends(require_api_access)])
@api_rate_limit()
async def get_visualization_data():
    """Get data formatted for D3.js visualizations"""
    if not mdsa_orchestrator:
        raise HTTPException(status_code=503, detail="Orchestrator not initialized")

    # Analyze request history for visualizations
    domain_stats = {}
    latency_data = {}
    timeline_buckets = {}

    for req in request_history:
        domain = req.get('domain', 'unknown')
        latency = req.get('latency_ms', 0)
        timestamp = req.get('timestamp', '')
        status = req.get('status', 'unknown')

        # Domain statistics
        if domain not in domain_stats:
            domain_stats[domain] = {
                'requests': 0,
                'successes': 0,
                'latencies': []
            }

        domain_stats[domain]['requests'] += 1
        domain_stats[domain]['latencies'].append(latency)
        if status == 'success':
            domain_stats[domain]['successes'] += 1

        # Latency heatmap data (by hour)
        if timestamp:
            try:
                dt = datetime.fromisoformat(timestamp)
                hour_bucket = dt.strftime('%H:00')
                if hour_bucket not in latency_data:
                    latency_data[hour_bucket] = {}
                if domain not in latency_data[hour_bucket]:
                    latency_data[hour_bucket][domain] = []
                latency_data[hour_bucket][domain].append(latency)
            except:
                pass

        # Timeline data (by minute)
        if timestamp:
            try:
                dt = datetime.fromisoformat(timestamp)
                minute_bucket = dt.strftime('%H:%M')
                timeline_buckets[minute_bucket] = timeline_buckets.get(minute_bucket, 0) + 1
            except:
                pass

    # Format Sankey data
    sankey_domains = []
    for domain, stats in domain_stats.items():
        sankey_domains.append({
            'name': domain,
            'requests': stats['requests'],
            'success_rate': stats['successes'] / stats['requests'] if stats['requests'] > 0 else 0
        })

    # Format heatmap data
    all_domains = list(domain_stats.keys())
    time_buckets = sorted(list(latency_data.keys()))[-12:]  # Last 12 hours

    heatmap_matrix = []
    for domain in all_domains:
        row = []
        for bucket in time_buckets:
            latencies = latency_data.get(bucket, {}).get(domain, [])
            avg_latency = sum(latencies) / len(latencies) if latencies else 0
            row.append(avg_latency)
        heatmap_matrix.append(row)

    # Format RAG data (RAG not exposed by orchestrator)
    global_docs = 0
    local_docs = {}

    # Format timeline data
    timeline_data = [
        {'timestamp': datetime.now().replace(hour=int(t.split(':')[0]), minute=int(t.split(':')[1])).isoformat(), 'count': count}
        for t, count in sorted(timeline_buckets.items())[-20:]  # Last 20 minutes
    ]

    # Format pie chart data
    pie_data = [
        {'domain': domain, 'requests': stats['requests']}
        for domain, stats in domain_stats.items()
    ]

    return {
        "sankey": {
            "domains": sankey_domains,
            "total_requests": len(request_history)
        },
        "heatmap": {
            "domains": all_domains,
            "time_buckets": time_buckets,
            "latencies": heatmap_matrix
        },
        "rag": {
            "global_docs": global_docs,
            "local_docs": local_docs
        },
        "timeline": {
            "timeline": timeline_data
        },
        "pie": pie_data
    }


# ============================================================================
# WebSocket Route
# ============================================================================

@app.websocket("/ws/metrics")
async def metrics_websocket(websocket: WebSocket):
    """WebSocket endpoint for real-time metrics streaming"""
    if not _get_session_user(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    active_connections.append(websocket)

    try:
        while True:
            # Keep connection alive and send aggregated metrics every 2 seconds
            # Use aggregated metrics from all registered apps
            aggregated = await get_metrics()
            local = get_current_metrics()

            # Format for monitor page compatibility
            metrics = {
                "timestamp": datetime.now().isoformat(),
                "domains": {
                    "total": aggregated.get('total_domains', 0),
                    "active": aggregated.get('total_domains', 0)
                },
                "requests": {
                    "total": aggregated.get('total_requests', 0),
                    "recent": local["requests"]["recent"]
                },
                "orchestrator": local["orchestrator"],
                "models": {
                    "total": aggregated.get('total_models', 0)
                },
                "rag": {
                    "global_documents": aggregated.get('rag_documents', 0),
                    "total_documents": aggregated.get('rag_documents', 0)
                },
                "apps": {
                    "total": aggregated.get('total_apps', 0),
                    "details": aggregated.get('apps_detail', [])
                }
            }

            await websocket.send_json(metrics)
            await asyncio.sleep(2)

            # Stop streaming once the user logs out or the session expires.
            if not _get_session_user(websocket):
                await websocket.close(code=1008)
                break

    except WebSocketDisconnect:
        pass
    finally:
        if websocket in active_connections:
            active_connections.remove(websocket)


# ============================================================================
# Helper Functions
# ============================================================================

def get_current_metrics() -> Dict:
    """Get current system metrics"""
    metrics = {
        "timestamp": datetime.now().isoformat(),
        "domains": {
            "total": len(mdsa_orchestrator.domains) if mdsa_orchestrator else 0,
            "active": 0  # TODO: Track active domains
        },
        "requests": {
            "total": len(request_history),
            "recent": len([r for r in request_history if datetime.fromisoformat(r['timestamp']) > datetime.now().replace(microsecond=0).replace(second=0)]) if request_history else 0
        },
        "rag": {"global_rag": {"document_count": 0}, "local_rags": {}},  # RAG not exposed by orchestrator
        "orchestrator": mdsa_orchestrator.get_stats() if mdsa_orchestrator else {}
    }

    return metrics


# ============================================================================
# Main Entry Point
# ============================================================================

if __name__ == "__main__":
    # Get port from environment or use default
    port = int(os.getenv('MDSA_DASHBOARD_PORT', MDSA_DASHBOARD_PORT))

    print(f"""
    ============================================================
    MDSA Control Dashboard
    ============================================================
    Dashboard URL: http://localhost:{port}
    Welcome Page: http://localhost:{port}/welcome
    Monitor Page: http://localhost:{port}/monitor

    This dashboard can control ALL applications built with MDSA,
    regardless of their framework (Flask, FastAPI, Django, etc.)
    ============================================================
    """)

    uvicorn.run(
        app,
        host=app_config.dashboard.host,
        port=port,
        log_level="info"
    )
