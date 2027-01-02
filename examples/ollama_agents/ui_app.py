"""
MDSA Agent Demo — FastAPI UI (Dashboard-Connected)
===================================================
Full integration with MDSA dashboard at http://localhost:9001

Connections:
  1. App Registry   — registers in ~/.mdsa/registry/apps.json
  2. Request Track  — POSTs every query to dashboard /api/requests/track
  3. Config Sync    — watches mdsa_config.json, live model reload
  4. RAG Proxy      — queries dashboard /api/rag/query (same ChromaDB)
  5. Health/Metrics — exposes /api/health, /api/metrics, /api/domains
  6. WS Monitor     — subscribes to dashboard /ws/metrics

Run:
    python examples/ollama_agents/ui_app.py
    # open http://localhost:7860

Dashboard:
    cd "MDSA-v02 final"
    $env:MDSA_DASHBOARD_PORT = "9001"
    python -m mdsa.ui.dashboard.app
    # open http://localhost:9001/welcome
"""

import asyncio
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import AsyncGenerator, Dict, List, Optional, Any
from urllib.parse import urlsplit

import requests as _requests
import uvicorn
from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse

# ── paths ────────────────────────────────────────────────────────────────────
ROOT       = Path(__file__).resolve().parents[2]   # repository root
CONFIG_PATH = ROOT / "mdsa" / "config" / "mdsa_config.json"
AGENTS_FILE = Path(__file__).parent / "agents.yaml"
sys.path.insert(0, str(ROOT))

# ── dashboard ─────────────────────────────────────────────────────────────────
DASHBOARD_URL  = os.getenv("MDSA_DASHBOARD_URL", "http://localhost:9001")
# Same value as MDSA_SERVICE_KEY in the dashboard's environment; needed for
# request tracking and knowledge-base search.
SERVICE_HEADERS = {"X-MDSA-Service-Key": os.getenv("MDSA_SERVICE_KEY", "")}
APP_ID         = "mdsa-demo-ui"
APP_PORT       = 7860
APP_BASE_URL   = f"http://localhost:{APP_PORT}"
CONFIDENCE_THRESHOLD = 0.30

# ── model assignments (overridden by mdsa_config.json when dashboard saves) ──
DOMAIN_MODELS: Dict[str, str] = {
    "medical":    "gemma3:4b-cloud",
    "finance":    "gemma3:12b-cloud",
    "it_support": "ministral-3:3b-cloud",
}
REASONING_MODEL = "lfm2.5-thinking:latest"
OLLAMA_URL = "http://localhost:11434"

DOMAIN_COLORS  = {"medical": "#C85250", "finance": "#2A7D4F", "it_support": "#2762A8"}
DOMAIN_LABELS  = {"medical": "Medical", "finance": "Finance", "it_support": "IT Support"}

AGENT_DEFS = [
    {"name": "medical_coder",     "domain": "medical",    "specialty": "ICD-10 / CPT coding"},
    {"name": "clinical_advisor",  "domain": "medical",    "specialty": "Diagnosis & treatment"},
    {"name": "finance_analyst",   "domain": "finance",    "specialty": "Financial analysis & tax"},
    {"name": "billing_agent",     "domain": "finance",    "specialty": "Invoices & payments"},
    {"name": "it_troubleshooter", "domain": "it_support", "specialty": "System errors & debugging"},
    {"name": "security_analyst",  "domain": "it_support", "specialty": "Security incidents & SSL"},
]

# ── in-memory metrics ─────────────────────────────────────────────────────────
_metrics: Dict[str, Any] = {
    "total_requests": 0,
    "successful": 0,
    "failed": 0,
    "total_latency_ms": 0.0,
    "domain_counts": {"medical": 0, "finance": 0, "it_support": 0},
    "requests": [],  # last 200
}
_dashboard_connected = False
_config_mtime: float = 0.0

# ── orchestrator singleton ────────────────────────────────────────────────────
_orch = None

def get_orchestrator():
    global _orch
    if _orch is not None:
        return _orch
    from mdsa.core.orchestrator import TinyBERTOrchestrator
    _orch = TinyBERTOrchestrator(log_level="WARNING", enable_reasoning=False, enable_rag=False)
    _orch.router.confidence_threshold = CONFIDENCE_THRESHOLD
    _orch.config.setdefault("orchestrator", {})["confidence_threshold"] = CONFIDENCE_THRESHOLD
    _register_domains(_orch)
    if AGENTS_FILE.exists():
        try:
            _orch.load_agent_declarations(str(AGENTS_FILE))
        except Exception:
            pass
    return _orch

def _register_domains(orch):
    orch.register_domain("medical",
        "Medical diagnosis treatment ICD-10 CPT coding clinical prescriptions",
        keywords=["patient","diagnosis","treatment","medication","prescription","doctor",
                  "hospital","symptom","ICD","CPT","clinical","disease","drug","vaccine","surgery"])
    orch.register_domain("finance",
        "Financial analysis invoices budgets expenses tax revenue profit billing",
        keywords=["invoice","payment","budget","expense","revenue","profit","loss","balance",
                  "tax","audit","finance","bill","cost","depreciation","capital","fiscal",
                  "accrued","payable","break-even","expenditure","risk","financial","vendor"])
    orch.register_domain("it_support",
        "IT troubleshooting software errors network security system configuration",
        keywords=["error","crash","bug","server","network","install","configure","password",
                  "login","system","cpu","memory","disk","ssl","docker","git","database",
                  "latency","api","ldap","unauthorized","access","breach","ip","portal"])

# ── config file watcher ───────────────────────────────────────────────────────
def _watch_config():
    """Background thread: reload DOMAIN_MODELS when mdsa_config.json changes."""
    global _config_mtime
    while True:
        try:
            if CONFIG_PATH.exists():
                mtime = CONFIG_PATH.stat().st_mtime
                if mtime != _config_mtime:
                    _config_mtime = mtime
                    cfg = json.loads(CONFIG_PATH.read_text())
                    dm = cfg.get("domain_models", {})
                    if dm:
                        DOMAIN_MODELS.update(dm)
                        print(f"[Config] Reloaded domain models from {CONFIG_PATH.name}: {dm}")
        except Exception as e:
            print(f"[Config] Watch error: {e}")
        time.sleep(5)

# ── dashboard registration ────────────────────────────────────────────────────
def _register_with_dashboard():
    """Register this app with the shared MDSA app registry."""
    global _dashboard_connected
    try:
        # Use the shared file-based registry (same one dashboard reads)
        from mdsa.core.app_registry import get_registry
        registry = get_registry()
        registry.register_app(
            app_id=APP_ID,
            app_name="MDSA Agent Demo UI",
            framework="fastapi",
            api_endpoint=APP_BASE_URL,
            health_check_url=f"{APP_BASE_URL}/api/health",
            metrics_url=f"{APP_BASE_URL}/api/metrics",
            metadata={"domains": list(DOMAIN_MODELS.keys()), "port": APP_PORT},
        )
        _dashboard_connected = True
        print(f"[Registry] Registered with MDSA app registry → dashboard can see this app")
    except Exception as e:
        print(f"[Registry] Registration failed (dashboard not running?): {e}")
        _dashboard_connected = False

def _track_to_dashboard(query: str, domain: str, status: str,
                         latency_ms: float, response_preview: str):
    """Fire-and-forget POST to dashboard request tracker."""
    try:
        _requests.post(
            f"{DASHBOARD_URL}/api/requests/track",
            json={
                "app_id":          APP_ID,
                "timestamp":       datetime.now().isoformat(),
                "query":           query,
                "domain":          domain,
                "status":          status,
                "latency_ms":      latency_ms,
                "response_preview": response_preview[:100],
            },
            headers=SERVICE_HEADERS,
            timeout=2,
        )
    except Exception:
        pass  # dashboard might not be running

# ── agent picker ──────────────────────────────────────────────────────────────
def _pick_agent(domain: str, query: str) -> str:
    q = query.lower()
    if domain == "it_support" and any(
        w in q for w in ["password","ssl","unauthorized","breach","access","vulnerability","security","certificate"]
    ):
        return "security_analyst"
    if domain == "medical" and any(w in q for w in ["icd","cpt","code","coding","diagnosis"]):
        return "medical_coder"
    if domain == "finance" and any(w in q for w in ["invoice","payment","bill","charge","pay"]):
        return "billing_agent"
    return {"medical": "clinical_advisor", "finance": "finance_analyst",
            "it_support": "it_troubleshooter"}.get(domain, "unknown")

# ── Ollama calls ──────────────────────────────────────────────────────────────
def _ollama_generate(prompt: str, model: str, max_tokens: int = 200) -> str:
    try:
        r = _requests.post(f"{OLLAMA_URL}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False,
                  "options": {"num_predict": max_tokens, "temperature": 0.6}},
            timeout=90)
        r.raise_for_status()
        return r.json().get("response", "").strip()
    except Exception as e:
        return f"[Error: {e}]"

async def _ollama_stream(prompt: str, model: str) -> AsyncGenerator[str, None]:
    import queue as q_mod
    loop = asyncio.get_event_loop()
    out_q: q_mod.Queue = q_mod.Queue()

    def _worker():
        try:
            with _requests.post(f"{OLLAMA_URL}/api/generate",
                json={"model": model, "prompt": prompt, "stream": True,
                      "options": {"num_predict": 280, "temperature": 0.6}},
                stream=True, timeout=90) as resp:
                for line in resp.iter_lines():
                    if line:
                        chunk = json.loads(line)
                        out_q.put(chunk.get("response", ""))
                        if chunk.get("done"):
                            break
        except Exception as e:
            out_q.put(f"\n[Stream error: {e}]")
        finally:
            out_q.put(None)

    threading.Thread(target=_worker, daemon=True).start()
    while True:
        chunk = await loop.run_in_executor(None, out_q.get)
        if chunk is None:
            break
        if chunk:
            yield chunk

# ── RAG proxy ─────────────────────────────────────────────────────────────────
def _rag_query(query: str, domain: str = "global", top_k: int = 3) -> List[Dict]:
    """Query dashboard's RAG (same ChromaDB used by dashboard)."""
    try:
        r = _requests.post(f"{DASHBOARD_URL}/api/rag/query",
            params={"query": query, "domain_id": domain, "top_k": top_k},
            headers=SERVICE_HEADERS,
            timeout=10)
        if r.status_code == 200:
            found = r.json()
            return [doc for scope in ("local", "global")
                    for doc in found.get(scope, {}).get("documents", [])][:top_k]
    except Exception:
        pass
    return []

# ── FastAPI app ───────────────────────────────────────────────────────────────
app = FastAPI(title="MDSA Agent Demo")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def reject_cross_site_posts(request: Request, call_next):
    """Only accept JSON POSTs sent by this page, not by other sites."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"error": "cross-origin request"}, status_code=403)
        if content_type != "application/json":
            return JSONResponse({"error": "expected application/json"}, status_code=415)
    return await call_next(request)

@app.on_event("startup")
async def startup():
    get_orchestrator()
    threading.Thread(target=_watch_config, daemon=True).start()
    threading.Thread(target=_register_with_dashboard, daemon=True).start()

# ─────────────────────────────────────────────────────────────────────────────
# Endpoints for dashboard to call (health / metrics / domains)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/health")
async def api_health():
    total = _metrics["total_requests"]
    avg_lat = (_metrics["total_latency_ms"] / total) if total else 0
    return {
        "status": "healthy",
        "app_id": APP_ID,
        "version": "2.1.0",
        "total_requests": total,
        "avg_latency_ms": round(avg_lat, 1),
        "dashboard_connected": _dashboard_connected,
        "timestamp": datetime.now().isoformat(),
    }

@app.get("/api/metrics")
async def api_metrics():
    total = _metrics["total_requests"]
    avg_lat = (_metrics["total_latency_ms"] / total) if total else 0
    return {
        "app_id": APP_ID,
        "total_requests": total,
        "successful": _metrics["successful"],
        "failed": _metrics["failed"],
        "avg_latency_ms": round(avg_lat, 1),
        "domain_distribution": _metrics["domain_counts"],
        "active_domains": list(DOMAIN_MODELS.keys()),
        "active_models": DOMAIN_MODELS,
        "requests": _metrics["requests"][-20:],  # last 20
    }

@app.get("/api/domains")
async def api_domains():
    domains = []
    for domain, model in DOMAIN_MODELS.items():
        agents = [a["name"] for a in AGENT_DEFS if a["domain"] == domain]
        domains.append({
            "domain_id":   domain,
            "name":        DOMAIN_LABELS.get(domain, domain),
            "model":       model,
            "agents":      agents,
            "color":       DOMAIN_COLORS.get(domain, "#888"),
            "query_count": _metrics["domain_counts"].get(domain, 0),
        })
    return {"domains": domains, "count": len(domains)}

# ─────────────────────────────────────────────────────────────────────────────
# Agent list
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/agents")
async def api_agents():
    out = [{**a, "model": DOMAIN_MODELS.get(a["domain"], "?"),
             "color": DOMAIN_COLORS.get(a["domain"], "#888")} for a in AGENT_DEFS]
    return {"agents": out, "domain_models": DOMAIN_MODELS,
            "dashboard_url": DASHBOARD_URL, "connected": _dashboard_connected}

@app.get("/api/stats")
async def api_stats():
    total = _metrics["total_requests"]
    return {
        "total": total,
        "success": _metrics["successful"],
        "avg_latency_ms": round(_metrics["total_latency_ms"] / total, 1) if total else 0,
        "domain_dist": _metrics["domain_counts"],
        "dashboard_connected": _dashboard_connected,
        "config_path": str(CONFIG_PATH),
        "config_exists": CONFIG_PATH.exists(),
    }

# ─────────────────────────────────────────────────────────────────────────────
# Query endpoint (routing + generation + tracking)
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/query")
async def api_query(req: Request):
    body = await req.json()
    query = body.get("query", "").strip()
    stream = body.get("stream", False)
    if not query:
        return JSONResponse({"error": "empty query"}, status_code=400)

    orch = get_orchestrator()
    t0 = time.perf_counter()
    result = orch.process_request(query)
    latency = round((time.perf_counter() - t0) * 1000, 1)

    meta   = result.get("metadata", {})
    domain = meta.get("domain") or result.get("domain") or "unknown"
    conf   = meta.get("confidence") or result.get("confidence", 0.0)
    status = result.get("status", "?")
    agent  = _pick_agent(domain, query)
    model  = DOMAIN_MODELS.get(domain, "ministral-3:3b-cloud")

    # Fetch RAG context from dashboard if available
    rag_ctx = _rag_query(query, domain=domain, top_k=2)
    rag_snippet = ""
    if rag_ctx:
        rag_snippet = "\n\nRelevant context from knowledge base:\n" + \
            "\n".join(f"- {r.get('content','')[:200]}" for r in rag_ctx[:2])

    # Update local metrics
    _metrics["total_requests"] += 1
    _metrics["total_latency_ms"] += latency
    if status in ("success", "escalated"):
        _metrics["successful"] += 1
    else:
        _metrics["failed"] += 1
    _metrics["domain_counts"][domain] = _metrics["domain_counts"].get(domain, 0) + 1

    prompt = (f"You are the {agent} specialist in {domain.replace('_',' ')}.\n"
              f"Answer concisely and precisely (3-4 sentences).{rag_snippet}\n"
              f"Question: {query}")

    if stream:
        async def event_stream():
            meta_chunk = json.dumps({
                "type": "meta",
                "domain": domain, "agent": agent, "model": model,
                "confidence": round(conf, 3), "status": status,
                "latency_ms": latency, "color": DOMAIN_COLORS.get(domain, "#888"),
                "rag_hits": len(rag_ctx), "dashboard_connected": _dashboard_connected,
            })
            yield f"data: {meta_chunk}\n\n"

            full_response = []
            async for chunk in _ollama_stream(prompt, model):
                full_response.append(chunk)
                yield f"data: {json.dumps({'type': 'token', 'text': chunk})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

            # Track to dashboard after stream completes
            resp_text = "".join(full_response)
            _metrics["requests"].append({
                "query": query[:80], "domain": domain, "agent": agent,
                "model": model, "latency_ms": latency, "status": status,
                "ts": datetime.now().isoformat(),
            })
            if len(_metrics["requests"]) > 200:
                _metrics["requests"].pop(0)

            threading.Thread(
                target=_track_to_dashboard,
                args=(query, domain, status, latency, resp_text[:120]),
                daemon=True
            ).start()

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    # Non-streaming
    response_text = _ollama_generate(prompt, model)
    _metrics["requests"].append({
        "query": query[:80], "domain": domain, "agent": agent,
        "model": model, "latency_ms": latency, "status": status,
        "ts": datetime.now().isoformat(),
    })
    threading.Thread(
        target=_track_to_dashboard,
        args=(query, domain, status, latency, response_text[:120]),
        daemon=True
    ).start()

    return {
        "domain": domain, "agent": agent, "model": model,
        "confidence": round(conf, 3), "status": status,
        "latency_ms": latency, "response": response_text,
        "color": DOMAIN_COLORS.get(domain, "#888"),
        "rag_hits": len(rag_ctx),
    }

# ─────────────────────────────────────────────────────────────────────────────
# RAG proxy
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/rag/query")
async def rag_query_proxy(req: Request):
    body = await req.json()
    results = _rag_query(body.get("query", ""), body.get("domain", "global"), body.get("top_k", 3))
    return {"results": results, "count": len(results), "source": "dashboard_rag"}

@app.get("/api/rag/stats")
async def rag_stats_proxy():
    try:
        r = _requests.get(f"{DASHBOARD_URL}/api/rag/stats",
                          headers=SERVICE_HEADERS, timeout=5)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return {"status": "dashboard_unavailable", "documents": 0}

# ─────────────────────────────────────────────────────────────────────────────
# Benchmark
# ─────────────────────────────────────────────────────────────────────────────
BENCHMARK_QUERIES = [
    ("medical",    "What ICD-10 code applies to type 2 diabetes with kidney complications?"),
    ("medical",    "Patient reports chest pain and shortness of breath — initial workup?"),
    ("medical",    "Recommend first-line treatment for hypertension"),
    ("medical",    "CPT code for echocardiogram with Doppler"),
    ("medical",    "Drug interaction between warfarin and aspirin"),
    ("finance",    "Generate invoice summary for Q2 software licensing expenses"),
    ("finance",    "Calculate estimated tax on $85,000 net revenue"),
    ("finance",    "Monthly expense report shows unexpected budget overrun"),
    ("finance",    "Summarise profit and loss for current quarter"),
    ("finance",    "Year-end closing entries for accrued expenses"),
    ("it_support", "Server returns 502 Bad Gateway — first steps to diagnose?"),
    ("it_support", "SSL certificate expired on login portal — how to renew?"),
    ("it_support", "Docker container exits immediately with code 137"),
    ("it_support", "Unauthorised access attempt from IP 192.168.1.50"),
    ("it_support", "CPU usage at 100 percent during batch job execution"),
]

@app.post("/api/benchmark")
async def api_benchmark():
    orch = get_orchestrator()
    results, domain_stats = [], {}
    for label, query in BENCHMARK_QUERIES:
        t0 = time.perf_counter()
        result = orch.process_request(query)
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        meta   = result.get("metadata", {})
        domain = meta.get("domain") or result.get("domain") or "unknown"
        conf   = round(meta.get("confidence") or result.get("confidence", 0.0), 3)
        correct = domain == label
        results.append({"label": label, "domain": domain, "correct": correct,
                         "confidence": conf, "latency_ms": elapsed, "query": query[:65]})
        ds = domain_stats.setdefault(label, {"correct": 0, "total": 0, "latencies": []})
        ds["total"] += 1
        ds["latencies"].append(elapsed)
        if correct:
            ds["correct"] += 1

    overall_correct = sum(1 for r in results if r["correct"])
    total = len(results)
    all_lats = sorted(r["latency_ms"] for r in results)
    per_domain = {
        d: {
            "accuracy": round(s["correct"] / s["total"] * 100, 1),
            "correct": s["correct"], "total": s["total"],
            "median_ms": round(sorted(s["latencies"])[len(s["latencies"]) // 2], 1),
            "color": DOMAIN_COLORS.get(d, "#888"),
        } for d, s in domain_stats.items()
    }
    return {
        "overall_accuracy": round(overall_correct / total * 100, 1),
        "correct": overall_correct, "total": total,
        "median_ms": round(all_lats[total // 2], 1),
        "per_domain": per_domain, "queries": results,
    }

# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def root():
    return HTMLResponse(HTML)


HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MDSA Agent Demo</title>
<style>
  :root {
    --bg:#FEFAE0;--surface:#FAEDCD;--surface2:#F4E1B0;--border:#E4C98A;
    --primary:#D4760B;--primary-d:#A85A06;--accent:#C85250;
    --success:#2A7D4F;--info:#2762A8;--text:#2E2A1E;--muted:#6B5F45;
    --medical:#C85250;--finance:#2A7D4F;--it:#2762A8;
    --radius:10px;--shadow:0 2px 12px rgba(80,50,10,.10);--shadow-lg:0 6px 28px rgba(80,50,10,.16);
  }
  *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
  body{font-family:'Segoe UI',system-ui,sans-serif;background:var(--bg);color:var(--text);height:100vh;display:flex;flex-direction:column;overflow:hidden}
  /* Header */
  header{background:var(--primary);color:#fff;padding:11px 22px;display:flex;align-items:center;gap:12px;box-shadow:0 3px 12px rgba(0,0,0,.18);flex-shrink:0}
  header h1{font-size:1.15rem;font-weight:700}
  .badge{background:rgba(255,255,255,.2);border-radius:20px;padding:2px 10px;font-size:.72rem;font-weight:600}
  .conn-dot{width:8px;height:8px;border-radius:50%;background:#888;flex-shrink:0;transition:background .3s}
  .conn-dot.connected{background:#5ecb8c;box-shadow:0 0 6px #5ecb8c}
  .conn-dot.disconnected{background:#e07070}
  .spacer{flex:1}
  header a{color:#fff;opacity:.85;font-size:.78rem;text-decoration:none;border:1px solid rgba(255,255,255,.35);border-radius:6px;padding:4px 11px;transition:opacity .2s;margin-left:4px}
  header a:hover{opacity:1}
  /* Layout */
  .layout{display:grid;grid-template-columns:270px 1fr;flex:1;overflow:hidden}
  /* Sidebar */
  aside{background:var(--surface);border-right:1px solid var(--border);overflow-y:auto;padding:14px 12px;display:flex;flex-direction:column;gap:12px}
  aside h2{font-size:.68rem;font-weight:700;text-transform:uppercase;letter-spacing:1.2px;color:var(--muted);padding:0 4px;margin-top:4px}
  .agent-card{border-radius:8px;padding:9px 11px;background:#fff;box-shadow:var(--shadow);border-left:4px solid var(--border);cursor:default;transition:transform .15s}
  .agent-card:hover{transform:translateY(-1px)}
  .agent-name{font-size:.82rem;font-weight:700;margin-bottom:2px}
  .agent-spec{font-size:.7rem;color:var(--muted);margin-bottom:4px}
  .agent-model{font-size:.64rem;background:var(--surface2);border-radius:3px;padding:1px 5px;display:inline-block;color:var(--primary-d);font-weight:600;border:1px solid var(--border)}
  .domain-label{font-size:.6rem;font-weight:700;text-transform:uppercase;border-radius:3px;padding:1px 5px;color:#fff;margin-left:5px}
  /* Status card */
  .status-card{background:#fff;border-radius:8px;padding:10px 12px;box-shadow:var(--shadow);font-size:.75rem}
  .status-row{display:flex;justify-content:space-between;margin-bottom:4px;align-items:center}
  .status-label{color:var(--muted);font-weight:600}
  .status-val{font-weight:700;font-size:.78rem}
  .status-ok{color:var(--success)}
  .status-err{color:var(--accent)}
  /* Main */
  main{display:flex;flex-direction:column;overflow:hidden}
  .tabs{display:flex;background:var(--surface);border-bottom:1px solid var(--border);padding:0 18px;flex-shrink:0}
  .tab{padding:11px 17px;font-size:.82rem;font-weight:600;cursor:pointer;color:var(--muted);border-bottom:3px solid transparent;transition:all .2s;user-select:none;white-space:nowrap}
  .tab.active{color:var(--primary);border-bottom-color:var(--primary)}
  .panel{display:none;flex:1;overflow-y:auto;padding:18px 22px;flex-direction:column;gap:14px}
  .panel.active{display:flex}
  /* Query */
  .query-box{background:#fff;border-radius:var(--radius);box-shadow:var(--shadow);padding:15px}
  .qbox-h{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
  .qbox-h h3{font-size:.75rem;font-weight:700;text-transform:uppercase;letter-spacing:.8px;color:var(--muted)}
  .rag-badge{font-size:.68rem;background:var(--surface2);border:1px solid var(--border);border-radius:4px;padding:2px 8px;color:var(--muted)}
  .rag-badge.active{background:#e8f5ee;border-color:#2A7D4F;color:#2A7D4F;font-weight:700}
  .query-row{display:flex;gap:8px}
  textarea{flex:1;border:1.5px solid var(--border);border-radius:8px;padding:9px 12px;font-size:.88rem;font-family:inherit;resize:vertical;min-height:66px;background:var(--bg);color:var(--text);outline:none;transition:border-color .2s}
  textarea:focus{border-color:var(--primary)}
  .btn{background:var(--primary);color:#fff;border:none;border-radius:8px;padding:9px 18px;font-size:.84rem;font-weight:700;cursor:pointer;transition:background .2s;white-space:nowrap;align-self:flex-end}
  .btn:hover{background:var(--primary-d)}
  .btn.sm{padding:5px 12px;font-size:.77rem}
  .btn.ghost{background:var(--surface2);color:var(--text);border:1.5px solid var(--border)}
  .btn.ghost:hover{background:var(--surface)}
  .btn:disabled{opacity:.45;cursor:not-allowed}
  .quick-btns{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px}
  .quick-btn{font-size:.7rem;padding:3px 9px;border:1.5px solid var(--border);border-radius:5px;cursor:pointer;background:var(--surface);color:var(--text);transition:all .15s}
  .quick-btn:hover{background:var(--surface2);border-color:var(--primary)}
  /* Result card */
  .result-card{background:#fff;border-radius:var(--radius);box-shadow:var(--shadow);overflow:hidden}
  .result-header{display:flex;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border);flex-wrap:wrap}
  .chip{border-radius:5px;padding:3px 10px;font-size:.73rem;font-weight:700}
  .chip.domain{color:#fff}
  .chip.agent{background:var(--surface2);color:var(--text);border:1px solid var(--border)}
  .chip.model{font-size:.67rem;background:var(--surface);color:var(--muted);border:1px solid var(--border);font-family:monospace}
  .chip.conf{background:#fff;border:1.5px solid var(--border);color:var(--muted);font-size:.7rem}
  .chip.rag{background:#e8f5ee;border:1px solid #2A7D4F;color:#2A7D4F;font-size:.67rem}
  .lat{font-size:.7rem;color:var(--muted);margin-left:auto}
  .result-body{padding:14px;font-size:.88rem;line-height:1.65;white-space:pre-wrap;min-height:50px}
  .result-body.streaming::after{content:'|';animation:blink .6s infinite;color:var(--primary)}
  @keyframes blink{0%,100%{opacity:1}50%{opacity:0}}
  /* Stats */
  .stats-row{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
  .stat-card{background:#fff;border-radius:8px;box-shadow:var(--shadow);padding:12px 14px;text-align:center}
  .stat-val{font-size:1.5rem;font-weight:800;color:var(--primary)}
  .stat-lbl{font-size:.67rem;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin-top:2px}
  /* Bench */
  .bench-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
  .bench-card{background:#fff;border-radius:8px;box-shadow:var(--shadow);padding:14px;text-align:center;border-top:4px solid var(--border)}
  .bench-acc{font-size:1.9rem;font-weight:800;margin-bottom:3px}
  .bench-sub{font-size:.7rem;color:var(--muted)}
  table{width:100%;border-collapse:collapse;font-size:.78rem;background:#fff;border-radius:8px;overflow:hidden;box-shadow:var(--shadow)}
  th{background:var(--surface2);padding:8px 11px;text-align:left;font-weight:700;font-size:.68rem;text-transform:uppercase;letter-spacing:.6px;color:var(--muted)}
  td{padding:7px 11px;border-top:1px solid var(--border)}
  tr:hover td{background:var(--bg)}
  .tick{color:var(--success);font-weight:700}
  .cross{color:var(--accent);font-weight:700}
  /* Monitor */
  .monitor-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
  .monitor-card{background:#fff;border-radius:8px;box-shadow:var(--shadow);padding:12px}
  .monitor-title{font-size:.7rem;font-weight:700;text-transform:uppercase;letter-spacing:.7px;color:var(--muted);margin-bottom:8px}
  .req-list{display:flex;flex-direction:column;gap:5px;max-height:280px;overflow-y:auto}
  .req-item{font-size:.75rem;padding:6px 9px;background:var(--surface);border-radius:5px;border-left:3px solid var(--border)}
  .req-q{font-weight:600;margin-bottom:2px}
  .req-meta{font-size:.67rem;color:var(--muted)}
  /* History */
  .history-list{display:flex;flex-direction:column;gap:8px}
  .history-item{background:#fff;border-radius:8px;box-shadow:var(--shadow);padding:11px 14px;cursor:pointer;transition:box-shadow .15s}
  .history-item:hover{box-shadow:var(--shadow-lg)}
  .history-q{font-size:.85rem;margin-bottom:4px;font-weight:600}
  .history-meta{font-size:.7rem;color:var(--muted)}
  .spinner{display:inline-block;width:12px;height:12px;border:2px solid var(--border);border-top-color:var(--primary);border-radius:50%;animation:spin .6s linear infinite}
  @keyframes spin{to{transform:rotate(360deg)}}
  ::-webkit-scrollbar{width:5px}
  ::-webkit-scrollbar-track{background:var(--surface)}
  ::-webkit-scrollbar-thumb{background:var(--border);border-radius:3px}
  .empty{color:var(--muted);font-size:.83rem;padding:18px;text-align:center}
  .section-hdr{display:flex;align-items:center;gap:10px}
  .divider{height:1px;background:var(--border);flex:1}
  .pill{border-radius:20px;padding:2px 10px;font-size:.68rem;font-weight:700}
</style>
</head>
<body>

<header>
  <svg width="22" height="22" fill="none" stroke="currentColor" stroke-width="2.2" viewBox="0 0 24 24">
    <path d="M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5"/>
  </svg>
  <h1>MDSA Agent Demo</h1>
  <span class="badge">v2.1.0</span>
  <div class="conn-dot" id="conn-dot" title="Dashboard connection"></div>
  <span id="conn-label" style="font-size:.72rem;opacity:.85">Connecting…</span>
  <div class="spacer"></div>
  <a href="http://localhost:9001/welcome" target="_blank">Dashboard</a>
  <a href="http://localhost:9001/admin/rag" target="_blank">RAG Upload</a>
  <a href="http://localhost:9001/admin/models" target="_blank">Model Config</a>
  <a href="http://localhost:9001/admin/monitor" target="_blank">Monitor</a>
</header>

<div class="layout">

  <!-- Sidebar -->
  <aside>
    <h2>Connection</h2>
    <div class="status-card" id="status-card">
      <div class="status-row"><span class="status-label">Dashboard</span><span id="s-dash" class="status-val">—</span></div>
      <div class="status-row"><span class="status-label">RAG docs</span><span id="s-rag" class="status-val">—</span></div>
      <div class="status-row"><span class="status-label">Config file</span><span id="s-cfg" class="status-val">—</span></div>
      <div class="status-row"><span class="status-label">Queries tracked</span><span id="s-tracked" class="status-val">0</span></div>
    </div>

    <h2>Agents</h2>
    <div id="agent-list"><div class="empty">Loading…</div></div>

    <h2>Active Models</h2>
    <div id="model-list"></div>
  </aside>

  <!-- Main -->
  <main>
    <div class="tabs">
      <div class="tab active" onclick="showTab('query',this)">Query</div>
      <div class="tab" onclick="showTab('benchmark',this)">Benchmark</div>
      <div class="tab" onclick="showTab('monitor',this)">Monitor</div>
      <div class="tab" onclick="showTab('history',this)">History</div>
    </div>

    <!-- Query Tab -->
    <div class="panel active" id="tab-query">
      <div class="query-box">
        <div class="qbox-h">
          <h3>Ask a question</h3>
          <span class="rag-badge" id="rag-badge">RAG: —</span>
        </div>
        <div class="query-row">
          <textarea id="query-input" placeholder="e.g. What ICD-10 code for type 2 diabetes with kidney complications?" rows="3"></textarea>
          <button class="btn" onclick="submitQuery()" id="submit-btn">Send</button>
        </div>
        <div class="quick-btns">
          <span style="font-size:.68rem;color:var(--muted);align-self:center">Quick:</span>
          <button class="quick-btn" onclick="sq('What ICD-10 code for type 2 diabetes with kidney complications?')">Diabetes ICD-10</button>
          <button class="quick-btn" onclick="sq('Patient has chest pain — recommend initial workup')">Chest pain</button>
          <button class="quick-btn" onclick="sq('Calculate tax liability on $85,000 net revenue')">Tax calc</button>
          <button class="quick-btn" onclick="sq('Generate invoice summary for Q2 software licensing')">Invoice Q2</button>
          <button class="quick-btn" onclick="sq('Server returns 502 Bad Gateway — first steps?')">502 Gateway</button>
          <button class="quick-btn" onclick="sq('SSL certificate expired on login portal — how to renew?')">SSL renew</button>
          <button class="quick-btn" onclick="sq('Unauthorised access attempt from IP 192.168.1.50 — respond?')">Security incident</button>
          <button class="quick-btn" onclick="sq('Drug interaction between warfarin and aspirin')">Drug interaction</button>
        </div>
      </div>
      <div id="result-area"></div>
      <div class="stats-row">
        <div class="stat-card"><div class="stat-val" id="s-total">0</div><div class="stat-lbl">Total Queries</div></div>
        <div class="stat-card"><div class="stat-val" id="s-lat">—</div><div class="stat-lbl">Avg Latency</div></div>
        <div class="stat-card"><div class="stat-val" id="s-med">0</div><div class="stat-lbl">Medical</div></div>
        <div class="stat-card"><div class="stat-val" id="s-fin">0</div><div class="stat-lbl">Finance</div></div>
      </div>
    </div>

    <!-- Benchmark Tab -->
    <div class="panel" id="tab-benchmark">
      <div style="display:flex;align-items:center;gap:12px">
        <button class="btn" onclick="runBenchmark()" id="bench-btn">Run Benchmark (15 queries)</button>
        <span id="bench-status" style="font-size:.82rem;color:var(--muted)"></span>
      </div>
      <div id="bench-results"></div>
    </div>

    <!-- Monitor Tab -->
    <div class="panel" id="tab-monitor">
      <div class="section-hdr" style="margin-bottom:4px">
        <span style="font-size:.75rem;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px">Live Monitoring</span>
        <div class="divider"></div>
        <button class="btn sm ghost" onclick="loadMonitor()">Refresh</button>
        <a href="http://localhost:9001/admin/monitor" target="_blank" class="btn sm" style="text-decoration:none">Open Dashboard Monitor</a>
      </div>
      <div class="monitor-grid">
        <div class="monitor-card" style="grid-column:1/4">
          <div class="monitor-title">Demo UI — Recent Requests</div>
          <div class="req-list" id="req-list"><div class="empty">No requests yet.</div></div>
        </div>
      </div>
      <div class="monitor-grid" id="dash-monitor-area">
        <div class="monitor-card" style="grid-column:1/4">
          <div class="monitor-title">Dashboard Requests (from all apps)</div>
          <div class="req-list" id="dash-req-list"><div class="empty">Requests are sent to the dashboard. <a href="http://localhost:9001/admin/monitor" target="_blank">Open its monitor</a> (login required).</div></div>
        </div>
      </div>
      <div class="monitor-grid">
        <div class="monitor-card">
          <div class="monitor-title">Domain Distribution</div>
          <div id="domain-dist"></div>
        </div>
        <div class="monitor-card">
          <div class="monitor-title">RAG Stats</div>
          <div id="rag-stats-panel"></div>
        </div>
        <div class="monitor-card">
          <div class="monitor-title">System</div>
          <div id="sys-stats"></div>
        </div>
      </div>
    </div>

    <!-- History Tab -->
    <div class="panel" id="tab-history">
      <div class="history-list" id="history-list">
        <div class="empty">No queries yet.</div>
      </div>
    </div>

  </main>
</div>

<script>
// html`...` escapes every ${value} unless it is itself html`...` output.
class Safe { constructor(s) { this.s = s; } toString() { return this.s; } }
const render = v => v instanceof Safe ? v.s
  : Array.isArray(v) ? v.map(render).join('')
  : String(v ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const html = (parts, ...values) =>
  new Safe(parts.reduce((out, part, i) => out + render(values[i-1]) + part));

const DOMAIN_COLORS = {medical:"#C85250",finance:"#2A7D4F",it_support:"#2762A8"};
const DOMAIN_LABELS = {medical:"Medical",finance:"Finance",it_support:"IT Support"};
const history = [];
let trackedCount = 0;

function showTab(id, el) {
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  document.querySelectorAll('.panel').forEach(p=>p.classList.remove('active'));
  el.classList.add('active');
  document.getElementById('tab-'+id).classList.add('active');
  if (id==='history') renderHistory();
  if (id==='monitor') loadMonitor();
}
function sq(q) { document.getElementById('query-input').value=q; }

// ── Agents / Models ───────────────────────────────────────────────────────────
async function loadAgents() {
  const d = await (await fetch('/api/agents')).json();
  document.getElementById('agent-list').innerHTML = d.agents.map(a=>html`
    <div class="agent-card" style="border-left-color:${a.color}">
      <div class="agent-name">${a.name}<span class="domain-label" style="background:${a.color}">${DOMAIN_LABELS[a.domain]||a.domain}</span></div>
      <div class="agent-spec">${a.specialty}</div>
      <div class="agent-model">${a.model}</div>
    </div>`).join('');
  document.getElementById('model-list').innerHTML = Object.entries(d.domain_models).map(([dom,m])=>html`
    <div style="display:flex;align-items:center;gap:7px;padding:6px 8px;background:#fff;border-radius:6px;margin-bottom:5px;border-left:3px solid ${DOMAIN_COLORS[dom]||'#ccc'};box-shadow:0 1px 4px rgba(0,0,0,.07)">
      <div style="font-size:.7rem;font-weight:700;color:${DOMAIN_COLORS[dom]};min-width:64px">${DOMAIN_LABELS[dom]||dom}</div>
      <div style="font-size:.67rem;color:#555;font-family:monospace">${m}</div>
    </div>`).join('');
  // Connection indicator
  const dot = document.getElementById('conn-dot');
  const lbl = document.getElementById('conn-label');
  if (d.connected) { dot.className='conn-dot connected'; lbl.textContent='Dashboard connected'; }
  else { dot.className='conn-dot disconnected'; lbl.textContent='Dashboard offline'; }
}

// ── Stats ─────────────────────────────────────────────────────────────────────
async function loadStats() {
  const s = await (await fetch('/api/stats')).json();
  document.getElementById('s-total').textContent = s.total||0;
  document.getElementById('s-lat').textContent = s.avg_latency_ms ? s.avg_latency_ms+'ms' : '—';
  document.getElementById('s-med').textContent = s.domain_dist?.medical||0;
  document.getElementById('s-fin').textContent = s.domain_dist?.finance||0;
  // sidebar status
  document.getElementById('s-dash').innerHTML = s.dashboard_connected
    ? '<span class="status-ok">Connected</span>' : '<span class="status-err">Offline</span>';
  document.getElementById('s-cfg').innerHTML = s.config_exists
    ? '<span class="status-ok">Synced</span>' : '<span class="status-err">Not found</span>';
  document.getElementById('s-tracked').textContent = trackedCount;
  // RAG badge
  const ragResp = await (await fetch('/api/rag/stats')).json();
  const ragDocs = ragResp.total_documents || ragResp.documents || 0;
  const ragBadge = document.getElementById('rag-badge');
  ragBadge.textContent = `RAG: ${ragDocs} docs`;
  ragBadge.className = ragDocs > 0 ? 'rag-badge active' : 'rag-badge';
  document.getElementById('s-rag').textContent = ragDocs + ' docs';
}

// ── Query ─────────────────────────────────────────────────────────────────────
async function submitQuery() {
  const q = document.getElementById('query-input').value.trim();
  if (!q) return;
  const btn = document.getElementById('submit-btn');
  btn.disabled=true; btn.innerHTML='<span class="spinner"></span>';
  document.getElementById('result-area').innerHTML=html`
    <div class="result-card">
      <div class="result-header"><span class="spinner"></span><span style="font-size:.82rem;color:var(--muted)">Routing…</span></div>
      <div class="result-body" style="color:var(--muted);font-size:.82rem">Waiting for response…</div>
    </div>`;
  try {
    const resp = await fetch('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:q,stream:true})});
    const reader = resp.body.getReader(); const dec = new TextDecoder();
    let meta=null, txt='';
    while(true) {
      const {done,value} = await reader.read(); if(done) break;
      for(const line of dec.decode(value,{stream:true}).split('\n')) {
        if(!line.startsWith('data: ')) continue;
        const p = JSON.parse(line.slice(6));
        if(p.type==='meta') {
          meta=p;
          document.getElementById('result-area').innerHTML=html`
            <div class="result-card">
              <div class="result-header">
                <span class="chip domain" style="background:${meta.color}">${DOMAIN_LABELS[meta.domain]||meta.domain}</span>
                <span class="chip agent">${meta.agent}</span>
                <span class="chip model">${meta.model}</span>
                <span class="chip conf">conf ${(meta.confidence*100).toFixed(0)}%</span>
                ${meta.rag_hits>0?html`<span class="chip rag">RAG ${meta.rag_hits} hits</span>`:''}
                ${meta.dashboard_connected?html`<span class="pill" style="background:#e8f5ee;color:#2A7D4F;border:1px solid #2A7D4F">Tracked</span>`:''}
                <span class="lat">${meta.latency_ms}ms routing</span>
              </div>
              <div class="result-body streaming" id="rb"></div>
            </div>`;
        } else if(p.type==='token') {
          txt+=p.text; const el=document.getElementById('rb'); if(el) el.textContent=txt;
        } else if(p.type==='done') {
          const el=document.getElementById('rb'); if(el) el.classList.remove('streaming');
          trackedCount++;
        }
      }
    }
    if(meta) history.unshift({query:q,...meta,response:txt,ts:new Date().toLocaleTimeString()});
    loadStats();
  } catch(e) {
    document.getElementById('result-area').innerHTML=html`<div class="result-card"><div class="result-body" style="color:var(--accent)">Error: ${e.message}</div></div>`;
  }
  btn.disabled=false; btn.textContent='Send';
}

document.addEventListener('DOMContentLoaded',()=>{
  document.getElementById('query-input').addEventListener('keydown',e=>{
    if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submitQuery();}
  });
});

// ── History ───────────────────────────────────────────────────────────────────
function renderHistory() {
  const el=document.getElementById('history-list');
  if(!history.length){el.innerHTML='<div class="empty">No queries yet.</div>';return;}
  el.innerHTML=history.map((h,i)=>html`
    <div class="history-item" onclick="restoreQuery(${i})">
      <div class="history-q">${h.query}</div>
      <div class="history-meta">
        <span style="color:${h.color};font-weight:700">${DOMAIN_LABELS[h.domain]||h.domain}</span>
        &nbsp;·&nbsp;${h.agent}&nbsp;·&nbsp;${h.model}
        &nbsp;·&nbsp;conf ${(h.confidence*100).toFixed(0)}%
        ${h.rag_hits>0?html`&nbsp;·&nbsp;<span style="color:#2A7D4F">RAG ${h.rag_hits} hits</span>`:''}
        &nbsp;·&nbsp;${h.latency_ms}ms&nbsp;·&nbsp;${h.ts}
      </div>
    </div>`).join('');
}
function restoreQuery(i) {
  const h=history[i];
  document.getElementById('query-input').value=h.query;
  showTab('query',document.querySelectorAll('.tab')[0]);
  document.getElementById('result-area').innerHTML=html`
    <div class="result-card">
      <div class="result-header">
        <span class="chip domain" style="background:${h.color}">${DOMAIN_LABELS[h.domain]||h.domain}</span>
        <span class="chip agent">${h.agent}</span>
        <span class="chip model">${h.model}</span>
        <span class="chip conf">conf ${(h.confidence*100).toFixed(0)}%</span>
        <span class="lat">${h.latency_ms}ms</span>
      </div>
      <div class="result-body">${h.response}</div>
    </div>`;
}

// ── Monitor ───────────────────────────────────────────────────────────────────
async function loadMonitor() {
  // Local requests
  try {
    const d = await (await fetch('/api/metrics')).json();
    const reqs = d.requests || [];
    document.getElementById('req-list').innerHTML = reqs.length
      ? [...reqs].reverse().slice(0,20).map(r=>html`
          <div class="req-item" style="border-left-color:${DOMAIN_COLORS[r.domain]||'#ccc'}">
            <div class="req-q">${r.query}</div>
            <div class="req-meta">${DOMAIN_LABELS[r.domain]||r.domain} &nbsp;·&nbsp; ${r.agent} &nbsp;·&nbsp; ${r.model} &nbsp;·&nbsp; ${r.latency_ms}ms &nbsp;·&nbsp; ${r.ts}</div>
          </div>`).join('')
      : '<div class="empty">No requests yet.</div>';

    // Domain distribution
    document.getElementById('domain-dist').innerHTML = Object.entries(d.domain_distribution||d.active_domains||{}).length
      ? Object.entries(d.domain_distribution||{}).map(([dom,cnt])=>html`
          <div style="display:flex;align-items:center;gap:7px;margin-bottom:5px">
            <div style="font-size:.72rem;font-weight:700;color:${DOMAIN_COLORS[dom]||'#888'};min-width:70px">${DOMAIN_LABELS[dom]||dom}</div>
            <div style="flex:1;background:var(--surface);border-radius:3px;height:6px">
              <div style="height:6px;border-radius:3px;background:${DOMAIN_COLORS[dom]||'#888'};width:${Math.min(100,(cnt/(d.total_requests||1))*100)}%"></div>
            </div>
            <div style="font-size:.7rem;color:var(--muted)">${cnt}</div>
          </div>`).join('')
      : '<div class="empty">No data.</div>';

    // System stats
    document.getElementById('sys-stats').innerHTML = html`
      <div class="status-row"><span class="status-label">Total</span><span class="status-val">${d.total_requests}</span></div>
      <div class="status-row"><span class="status-label">Success</span><span class="status-val status-ok">${d.successful}</span></div>
      <div class="status-row"><span class="status-label">Failed</span><span class="status-val">${d.failed}</span></div>
      <div class="status-row"><span class="status-label">Avg latency</span><span class="status-val">${d.avg_latency_ms}ms</span></div>`;
  } catch(e) {}

  // RAG stats
  try {
    const rs = await (await fetch('/api/rag/stats')).json();
    document.getElementById('rag-stats-panel').innerHTML = html`
      <div class="status-row"><span class="status-label">Total docs</span><span class="status-val">${rs.total_documents||rs.documents||0}</span></div>
      <div class="status-row"><span class="status-label">ChromaDB</span><span class="status-val ${rs.chromadb_enabled?'status-ok':'status-err'}">${rs.chromadb_enabled?'Active':'In-memory'}</span></div>
      <div class="status-row"><span class="status-label">Source</span><span class="status-val" style="font-size:.65rem">Dashboard RAG</span></div>
      <div style="margin-top:8px"><a href="http://localhost:9001/admin/rag" target="_blank" class="btn sm" style="text-decoration:none">Upload PDF</a></div>`;
  } catch(e) {
    document.getElementById('rag-stats-panel').innerHTML='<div class="empty">Connect dashboard for RAG.</div>';
  }
}

// ── Benchmark ─────────────────────────────────────────────────────────────────
async function runBenchmark() {
  const btn=document.getElementById('bench-btn');
  const st=document.getElementById('bench-status');
  btn.disabled=true; btn.innerHTML='<span class="spinner"></span> Running…'; st.textContent='Running 15 queries…';
  try {
    const d = await (await fetch('/api/benchmark',{method:'POST',headers:{'Content-Type':'application/json'}})).json();
    st.textContent=`Done — ${d.correct}/${d.total} correct`;
    const domainCards = Object.entries(d.per_domain).map(([dom,s])=>html`
      <div class="bench-card" style="border-top-color:${s.color}">
        <div style="font-size:.68rem;font-weight:700;text-transform:uppercase;letter-spacing:.7px;color:${s.color};margin-bottom:5px">${DOMAIN_LABELS[dom]||dom}</div>
        <div class="bench-acc" style="color:${s.color}">${s.accuracy}%</div>
        <div class="bench-sub">${s.correct}/${s.total} &nbsp;·&nbsp; ${s.median_ms}ms median</div>
      </div>`);
    const rows = d.queries.map(r=>html`
      <tr>
        <td><span style="color:${DOMAIN_COLORS[r.label]||'#888'};font-weight:700;font-size:.68rem">${DOMAIN_LABELS[r.label]||r.label}</span></td>
        <td>${r.query}</td>
        <td><span style="color:${DOMAIN_COLORS[r.domain]||'#888'};font-size:.73rem">${DOMAIN_LABELS[r.domain]||r.domain}</span></td>
        <td class="${r.correct?'tick':'cross'}">${r.correct?'✓':'✗'}</td>
        <td>${(r.confidence*100).toFixed(0)}%</td>
        <td>${r.latency_ms}ms</td>
      </tr>`);
    document.getElementById('bench-results').innerHTML=html`
      <div style="display:flex;align-items:center;gap:14px;padding:12px 0">
        <div style="font-size:2.2rem;font-weight:800;color:var(--primary)">${d.overall_accuracy}%</div>
        <div><div style="font-size:.85rem;font-weight:700">Overall accuracy</div>
        <div style="font-size:.73rem;color:var(--muted)">${d.correct}/${d.total} correct &nbsp;·&nbsp; ${d.median_ms}ms median</div></div>
      </div>
      <div class="bench-grid">${domainCards}</div>
      <table style="margin-top:12px">
        <thead><tr><th>Expected</th><th>Query</th><th>Routed to</th><th>OK</th><th>Conf</th><th>Latency</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  } catch(e) { st.textContent='Error: '+e.message; }
  btn.disabled=false; btn.textContent='Run Benchmark (15 queries)';
}

// ── Init ──────────────────────────────────────────────────────────────────────
loadAgents();
loadStats();
setInterval(loadStats, 8000);
setInterval(()=>{ if(document.getElementById('tab-monitor').classList.contains('active')) loadMonitor(); }, 10000);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    import socket
    port = APP_PORT
    for p in [7860, 7861, 7862, 8080]:
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", p))
            port = p
            break
        except OSError:
            continue

    print("=" * 60)
    print(f"  MDSA Agent Demo UI  ->  http://localhost:{port}")
    print(f"  MDSA Dashboard      ->  http://localhost:9001")
    print(f"  Config sync         ->  {CONFIG_PATH}")
    print(f"  App registry        ->  ~/.mdsa/registry/apps.json")
    print("=" * 60)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
