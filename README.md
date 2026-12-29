# MDSA: Multi-Domain Specialized Agentic Orchestration Framework

**Lightweight orchestration framework for domain-focused enterprise AI applications.**

[![PyPI](https://img.shields.io/pypi/v/mdsa-framework.svg)](https://pypi.org/project/mdsa-framework/)
[![Python](https://img.shields.io/badge/python-3.9%2B-green.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-orange.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-358%20passing-brightgreen.svg)](#testing)

---

## What MDSA Is

MDSA routes natural language queries to domain-specialised models using a compact transformer-based classifier instead of a large generative model. The router runs on commodity CPU hardware and adds approximately 13 milliseconds of latency per request.

The framework is designed for enterprises whose query traffic falls into a fixed set of domains (clinical, legal, financial, technical support, etc.) and who require local deployment, predictable cost, or data residency.

---

## What's New in v2.1.0

Version 2.1.0 is a research preview. The specialist agents are still in progress. New since v2.0.0:

- **`mdsa.agents`** — declarative agent registry with YAML/JSON loading and schema validation
- **`mdsa.audit`** — structured JSON Lines audit logger covering authentication, query, and configuration events
- **`mdsa.mcp`** — Model Context Protocol connector registry for external tool and data integration
- **`mdsa.validation.pipeline`** — pre- and post-execution validators (query safety, response quality, domain policy)
- **`mdsa.core.platform_compat`** — Windows / Python 3.13 compatibility patches (WMI hang mitigation)

Carried forward from v2.0.0: database-backed authentication (bcrypt + JWT), RBAC (owner / admin / analyst / viewer), per-role rate limiting, externalised configuration via environment variables.

---

## Install

```bash
pip install mdsa-framework
```

From source:

```bash
git clone https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework.git
cd MDSA-Orchestration-Framework
pip install -e .
```

Optional extras: `[dev]`, `[gpu]`, `[faiss]`, `[pinecone]`, `[docs]`.

---

## Quick Start

```python
from mdsa import MDSA

mdsa = MDSA(log_level="INFO")
mdsa.register_domain(
    name="medical_billing",
    description="Medical billing, charges, payment plans",
    keywords=["bill", "charge", "payment", "invoice"],
)
result = mdsa.process_request("Calculate billing charges for office visit CPT 99213")
print(result["domain"], result["confidence"])
```

Run the dashboard:

```bash
python -m mdsa.ui.dashboard.app
# http://localhost:9000
```

---

## Verified Performance

All numbers below are from benchmarks committed to this repository. Source files: `tests/performance/results/`.

### Routing Latency (CPU only)

| Configuration | Median | P95 | Mean |
|---|---:|---:|---:|
| TinyBERT active | 12.75 ms | 3,679 ms* | 196 ms |
| Keyword fallback | 3.52 ms | 4.30 ms | 3.58 ms |

\* P95 includes one-time TinyBERT model download on the first query. Warm latency is 11–17 ms.

Hardware: Intel 12-core CPU, 15.63 GB RAM, no GPU, Windows 11.
Sample size: 20 sequential queries.
Source: `tests/performance/results/latency_results.json`.

### Routing Accuracy — Medical Domains

64 labelled queries across 4 medical subdomains.

| Subdomain | Precision | Recall | F1 |
|---|---:|---:|---:|
| Medical Coding | 90.00% | 56.25% | 69.23 |
| Claims Processing | 62.50% | 62.50% | 62.50 |
| Appointment Scheduling | 70.59% | 75.00% | 72.73 |
| Medical Billing | 38.10% | 50.00% | 43.24 |
| **Overall** | — | — | **60.94%** |

Source: `tests/performance/results/accuracy_results.json`.

The lower accuracy reflects high inter-class semantic overlap. The phrase *preauthorisation for an MRI* legitimately falls under either Billing or Claims Processing; this ambiguity is intrinsic to the data, not a model failure.

### Model Footprint

- TinyBERT (`huawei-noah/TinyBERT_General_6L_768D`): 66.96 M parameters
- Optional reasoning module (Phi-2): 2.7 B parameters
- Memory at idle (router only): approximately 400 MB

### Not Yet Measured

End-to-end pipeline latency, retrieval precision, and head-to-head framework benchmarks have not been measured in the current release. Phase 3 (knowledge retrieval integration) and Phase 4 (response cache, full validators) are required before those numbers can be reported.

---

## Architecture (Implemented Components)

```
User Query
    │
    ▼
TinyBERT Router  ◀── Domain Embedding Cache
    │
    ▼
Validation Pipeline  (query safety, schema)
    │
    ▼
Hybrid Orchestrator
    │
    ├── Domain Specialist (Ollama / cloud)   [Phase 3 — integration ongoing]
    └── Reasoning Module (optional, Phi-2)
    │
    ▼
Response Validator → Audit Log → Dashboard
```

---

## Features (v2.1.0)

| Feature | Module |
|---|---|
| Database-backed auth (bcrypt + JWT) | `mdsa.auth.secure_auth` |
| RBAC: owner / admin / analyst / viewer | `mdsa.auth.secure_auth` |
| Rate limiting per role | `mdsa.core.rate_limit` |
| Audit logging (JSONL) | `mdsa.audit.logger` |
| Validation pipeline | `mdsa.validation.pipeline` |
| Agent declarations (YAML/JSON) | `mdsa.agents.declarations` |
| MCP connector registry | `mdsa.mcp.registry` |
| FastAPI monitoring dashboard | `mdsa.ui.dashboard.app` |
| Async batch execution | `mdsa.async_.manager` |
| Encrypted API key storage | `mdsa.tools.encryption` |

---

## Testing

```bash
pytest tests/ -v --no-cov
```

Current state: 358 tests passing, 1 skipped (memory-bound integration test). Coverage report via `pytest --cov=mdsa --cov-report=html`.

Performance benchmarks:

```bash
python tests/performance/benchmark_latency.py
python tests/performance/benchmark_accuracy.py
```

---

## Roadmap

**v2.2 (next)** — Phase 3 integration: domain specialist model wiring with Ollama, dual knowledge retrieval activation, end-to-end pipeline benchmarks against published results.

**v2.3** — Phase 4: response cache with MD5 keys and FIFO eviction, expanded validator catalogue, comparative benchmarks against LangChain, AutoGen, and CrewAI on identical hardware.

**v3.0** — Multi-agent conversation primitives, mixture-of-experts routing, automated domain discovery from query logs.

---

## Project Structure

```
mdsa/
├── core/                # Orchestrator, router, state machine, config, db, validation
├── agents/              # Agent declaration registry (v2.1)
├── async_/              # Async query execution
├── audit/               # Audit logger (v2.1)
├── auth/                # Database-backed auth (v2.0+)
├── cli/                 # Command-line interface
├── communication/       # Inter-component messaging
├── config/              # Platform detector, port config
├── domains/             # Domain registry, executor, validators
├── integrations/        # Ollama and cloud adapters
├── mcp/                 # Model Context Protocol registry (v2.1)
├── memory/              # Dual RAG (Phase 3)
├── models/              # Model registry, loader, manager
├── monitoring/          # Metrics, request tracking
├── rag/                 # Unified RAG (Phase 3)
├── tools/               # Tool registry, smart executor, user management
├── ui/                  # FastAPI dashboard
├── utils/               # Hardware detection, helpers, logging
└── validation/          # Pre/post execution pipeline (v2.1)
```

---

## Citation

```bibtex
@software{mdsa2026,
  author    = {Mani, Vignesh},
  title     = {{MDSA}: A Multi-Domain Specialised Agentic Orchestration Framework},
  year      = {2026},
  version   = {2.1.0},
  publisher = {GitHub},
  url       = {https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework}
}
```

---

## License

Apache License 2.0. See [LICENSE](LICENSE).

---

## Links

- PyPI: https://pypi.org/project/mdsa-framework/
- Repository: https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework
- Issue tracker: https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework/issues
