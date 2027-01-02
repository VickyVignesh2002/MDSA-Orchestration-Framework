"""
MDSA Ollama Agents Demo
=======================
3 domains  |  6 agents  |  Ollama backend (auto-detects available model)

Domains:  medical | finance | it_support
Agents:   medical_coder, clinical_advisor, finance_analyst,
          billing_agent, it_troubleshooter, security_analyst

Run:
    python demo.py                  # full demo with routing + Ollama responses
    python demo.py --routing-only   # routing only (no Ollama needed)
    python demo.py --model NAME     # force a specific Ollama model

Requirements:
    pip install mdsa-framework requests pyyaml
"""

import argparse
import os
import sys
import time
from pathlib import Path

# ── confidence threshold for keyword fallback (Python 3.13 has no TinyBERT) ──
CONFIDENCE_THRESHOLD = 0.30

# Preferred models in priority order — first one that fits in RAM wins
PREFERRED_MODELS = [
    "ministral-3:3b-cloud",
    "llama3.2:3b-instruct-q4_0",
    "llama3.2:latest",
    "mistral:7b-instruct-q4_0",
    "phi3:mini",
]

AGENTS_FILE = Path(__file__).parent / "agents.yaml"


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _detect_ollama_model(force_model: str = None) -> tuple:
    """
    Returns (is_available: bool, model_name: str).
    Picks the first PREFERRED_MODEL that Ollama has AND can generate with.
    """
    try:
        import requests
        r = requests.get("http://localhost:11434/api/tags", timeout=3)
        if r.status_code != 200:
            return False, None
        available = {m["name"] for m in r.json().get("models", [])}
    except Exception:
        return False, None

    candidates = [force_model] if force_model else PREFERRED_MODELS
    for model in candidates:
        if model not in available:
            continue
        # Quick smoke-test: try generating 1 token
        try:
            resp = requests.post(
                "http://localhost:11434/api/generate",
                json={"model": model, "prompt": "hi", "stream": False,
                      "options": {"num_predict": 1}},
                timeout=15,
            )
            if resp.status_code == 200:
                return True, model
        except Exception:
            continue
    return True, None  # Ollama is up but no usable model found


def _ask_ollama(prompt: str, model: str) -> str:
    """Direct Ollama generate call."""
    import requests
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"num_predict": 150, "temperature": 0.5},
    }
    try:
        r = requests.post(
            "http://localhost:11434/api/generate",
            json=payload,
            timeout=60,
        )
        r.raise_for_status()
        return r.json().get("response", "").strip()
    except Exception as e:
        return f"[Ollama error: {e}]"


def _sep(title: str = "") -> None:
    width = 72
    print("\n" + "=" * width)
    if title:
        print(f"  {title}")
        print("=" * width)


def _agent_for_domain(agent_registry, domain: str, query: str) -> str:
    """Pick the right agent for a domain based on query keywords."""
    agents = agent_registry.by_domain(domain)
    if not agents:
        return "unknown_agent"

    # Simple rule: security keywords → security_analyst, else first agent
    security_words = {"password", "login", "hack", "breach", "vulnerability",
                      "unauthorized", "access", "permission", "ssl", "certificate"}
    if domain == "it_support" and any(w in query.lower() for w in security_words):
        for a in agents:
            if a.name == "security_analyst":
                return a.name

    coding_words = {"icd", "cpt", "code", "hcpcs", "diagnosis"}
    if domain == "medical" and any(w in query.lower() for w in coding_words):
        for a in agents:
            if a.name == "medical_coder":
                return a.name

    billing_words = {"invoice", "payment", "bill", "charge", "pay"}
    if domain == "finance" and any(w in query.lower() for w in billing_words):
        for a in agents:
            if a.name == "billing_agent":
                return a.name

    return agents[0].name  # default: first agent for the domain


# ─────────────────────────────────────────────────────────────────────────────
# Setup
# ─────────────────────────────────────────────────────────────────────────────

def build_orchestrator(active_model: str, routing_only: bool):
    from mdsa.core.orchestrator import TinyBERTOrchestrator

    use_ollama = (not routing_only) and (active_model is not None)

    orchestrator = TinyBERTOrchestrator(
        log_level="WARNING",
        enable_reasoning=False,
        enable_rag=False,
        ollama_base_url="http://localhost:11434",
    )

    # Tune confidence threshold (keyword fallback on Python 3.13)
    orchestrator.router.confidence_threshold = CONFIDENCE_THRESHOLD
    orchestrator.config.setdefault("orchestrator", {})["confidence_threshold"] = CONFIDENCE_THRESHOLD

    model_arg = f"ollama://{active_model}" if use_ollama else None

    orchestrator.register_domain(
        "medical",
        "Medical diagnosis, treatment, ICD-10 coding, CPT codes, prescriptions, clinical advice",
        keywords=["patient", "diagnosis", "treatment", "medication", "prescription",
                  "doctor", "hospital", "symptom", "ICD", "CPT", "clinical", "disease"],
        model_name=model_arg,
    )
    orchestrator.register_domain(
        "finance",
        "Financial analysis, invoices, budgets, expenses, tax, revenue, profit, billing",
        keywords=["invoice", "payment", "budget", "expense", "revenue", "profit",
                  "loss", "balance", "tax", "audit", "finance", "bill", "cost"],
        model_name=model_arg,
    )
    orchestrator.register_domain(
        "it_support",
        "IT troubleshooting, software errors, network issues, security, system configuration",
        keywords=["error", "crash", "bug", "server", "network", "install", "configure",
                  "password", "login", "system", "cpu", "memory", "disk", "ssl"],
        model_name=model_arg,
    )

    return orchestrator


# ─────────────────────────────────────────────────────────────────────────────
# Demo queries
# ─────────────────────────────────────────────────────────────────────────────

DEMO_QUERIES = [
    # Medical
    ("medical",    "What ICD-10 code applies to type 2 diabetes with kidney complications?"),
    ("medical",    "Patient reports chest pain and shortness of breath — recommend initial workup"),
    # Finance
    ("finance",    "Generate an invoice summary for Q2 software licensing expenses"),
    ("finance",    "Calculate estimated tax liability on $85,000 net revenue for a small business"),
    # IT Support
    ("it_support", "Server returns 502 Bad Gateway — what are the first steps to diagnose?"),
    ("it_support", "SSL certificate expired on our login portal — how do I renew it quickly?"),
]


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="MDSA Ollama Agents Demo")
    parser.add_argument("--routing-only", action="store_true",
                        help="Skip Ollama generation; show routing only")
    parser.add_argument("--model", default=None,
                        help="Force a specific Ollama model name")
    args = parser.parse_args()

    _sep("MDSA Ollama Agents Demo  |  v2.1.0")
    print("Domains : medical | finance | it_support")
    print("Agents  : medical_coder, clinical_advisor, finance_analyst,")
    print("          billing_agent, it_troubleshooter, security_analyst")

    # Auto-detect Ollama + working model
    ollama_up, active_model = _detect_ollama_model(force_model=args.model)
    routing_only = args.routing_only or not ollama_up or (active_model is None)

    print(f"Model   : {active_model or '(none)'}")

    if routing_only:
        if args.routing_only:
            print("\n[!]  Routing-only mode (--routing-only flag)")
        elif not ollama_up:
            print("\n[!]  Routing-only mode (Ollama not running)")
            print("     Start Ollama: ollama serve")
        else:
            print("\n[!]  Routing-only mode (no usable model found in Ollama)")
            print(f"     Preferred: {', '.join(PREFERRED_MODELS[:3])}")
            print("     Pull one : ollama pull ministral-3:3b-cloud")
    else:
        print(f"\n[OK] Ollama running — generation enabled ({active_model})")

    # Build orchestrator
    print("\nInitialising orchestrator...")
    orchestrator = build_orchestrator(active_model, routing_only)

    # Load agent declarations
    print(f"Loading agents from {AGENTS_FILE.name}...")
    n = orchestrator.load_agent_declarations(str(AGENTS_FILE))
    print(f"[OK] {n} agents loaded\n")

    # List agents
    agents_all = orchestrator.get_registered_agents()
    print(f"{'Agent':<22} {'Domain':<12} {'Model':<38} Tools")
    print("-" * 90)
    for a in agents_all:
        tools = ", ".join(a.get("tools", [])[:2]) or "—"
        print(f"{a['name']:<22} {a['domain']:<12} {a['model']:<38} {tools}")

    # Process queries
    _sep("Query Routing + Response")
    results_log = []

    for expected_domain, query in DEMO_QUERIES:
        print(f"\nQuery  : {query}")
        t0 = time.perf_counter()
        result = orchestrator.process_request(query)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        meta     = result.get("metadata", {})
        status   = result.get("status", "?")
        domain   = meta.get("domain") or result.get("domain", "?")
        conf     = meta.get("confidence") or result.get("confidence", 0.0)
        correct  = (domain == expected_domain)
        agent    = _agent_for_domain(orchestrator.agent_registry, domain, query)

        print(f"Domain : {domain:<14}  conf={conf:.2f}  status={status}  "
              f"agent={agent}  {'CORRECT' if correct else 'WRONG':<8}  {elapsed_ms:.1f}ms")

        # Generate response via Ollama if available
        if not routing_only and active_model:
            agent_decl = orchestrator.agent_registry.get(agent)
            disclaimer = (agent_decl.policy.get("disclaimer", "")
                          if agent_decl else "")
            prompt = (
                f"You are the {agent} agent specialising in {domain}.\n"
                f"Answer concisely (2-3 sentences).\n"
                f"Question: {query}"
            )
            print("Generating response via Ollama...")
            response = _ask_ollama(prompt, model=active_model)
            print(f"Response: {response}")
            if disclaimer:
                print(f"[Disclaimer: {disclaimer}]")

        results_log.append({
            "query": query,
            "expected": expected_domain,
            "domain": domain,
            "correct": correct,
            "conf": conf,
            "agent": agent,
            "latency_ms": elapsed_ms,
        })

    # Summary
    _sep("Summary")
    correct_count = sum(1 for r in results_log if r["correct"])
    total = len(results_log)
    avg_lat = sum(r["latency_ms"] for r in results_log) / total
    avg_conf = sum(r["conf"] for r in results_log) / total

    print(f"Routing accuracy : {correct_count}/{total} = {correct_count/total*100:.1f}%")
    print(f"Average latency  : {avg_lat:.1f} ms")
    print(f"Average conf     : {avg_conf:.2f}")

    stats = orchestrator.get_stats()
    print(f"\nOrchestrator stats:")
    print(f"  Total requests : {stats['requests_total']}")
    print(f"  Success        : {stats['requests_success']}")
    print(f"  Average latency: {stats['average_latency_ms']:.1f} ms")

    print(f"\nDomain distribution:")
    for domain, info in stats.get("domain_stats", {}).items():
        count = info.get("query_count", info) if isinstance(info, dict) else info
        print(f"  {domain}: {count}")

    _sep("DONE")


if __name__ == "__main__":
    main()
