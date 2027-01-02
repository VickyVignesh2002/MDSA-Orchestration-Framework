# MDSA: Multi-Domain Specialized Agentic Orchestration Framework

**Lightweight orchestration framework for domain-focused enterprise AI applications.**

[![PyPI](https://img.shields.io/pypi/v/mdsa-framework.svg)](https://pypi.org/project/mdsa-framework/)
[![Python](https://img.shields.io/badge/python-3.9%2B-green.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache%202.0-orange.svg)](LICENSE)
[![Tests](https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework/actions/workflows/tests.yml/badge.svg)](https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework/actions/workflows/tests.yml)

---

## What MDSA Is

MDSA routes natural language queries to domain-specialised models using a small pretrained encoder or keyword matching instead of a large generative model. Routing runs on a CPU.

The framework is designed for enterprises whose query traffic falls into a fixed set of domains (clinical, legal, financial, technical support, etc.) and who require local deployment, predictable cost, or data residency.

---

## What's New in 2.1.1

Version 2.1.1 is a research preview that fixes security and routing defects in 2.1.0. If you run the dashboard, upgrade.

- Dashboard data endpoints now require a login. Applications that report to the dashboard need `MDSA_SERVICE_KEY`.
- Clear queries are answered in keyword mode instead of always being escalated.
- TinyBERT routing works on Python 3.13 and later.
- Unsupported performance and comparison figures have been withdrawn.

See the [release notes](RELEASE_NOTES.md) before upgrading and the [changelog](CHANGELOG.md) for the full list.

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
print(result["metadata"]["domain"], result["metadata"]["confidence"])
```

Run the dashboard:

```bash
python -m mdsa.ui.dashboard.app
# http://localhost:9000
```

---

## Measured Routing Accuracy

| Router | Medical (64) | E-commerce (160) | HR (160) |
|---|---:|---:|---:|
| Keyword | 79.7% (68-88) | 73.8% (66-80) | 70.6% (63-77) |
| TinyBERT + keyword override | 60.9% (49-72) | 45.0% (38-53) | 53.8% (46-61) |
| MiniLM, descriptions + keywords * | 93.8% (85-98) | 81.2% (74-86) | 88.1% (82-92) |

Accuracy on three small sets of labelled queries, four domains each, with 95% confidence intervals. \* Experimental baseline, not part of the package yet.

**Recommendation:** set `MDSA_DISABLE_TINYBERT=1` to use keyword routing in this release. TinyBERT is used without fine-tuning and scores lower, and the gap widens when the default `general` domain is registered. A sentence-encoder router is planned for 2.2.

Method, data, limits and timing: [benchmarks/README.md](benchmarks/README.md). End-to-end latency, retrieval quality, answer quality and comparisons with other frameworks have not been measured.

---

## Architecture (Implemented Components)

```
User Query
    │
    ▼
Router (TinyBERT or keywords)
    │
    ▼
Validation Pipeline  (query safety, schema)
    │
    ▼
Hybrid Orchestrator
    │
    ├── Domain Specialist (Ollama)   [integration ongoing]
    └── Reasoning Module (optional, Phi-2)
    │
    ▼
Response Validator → Audit Log → Dashboard
```

---

## Features

| Feature | Module |
|---|---|
| Database-backed auth (bcrypt + JWT) | `mdsa.auth.secure_auth` |
| RBAC: owner / admin / analyst / viewer | `mdsa.auth.secure_auth` |
| Rate limiting per role | `mdsa.core.rate_limit` |
| Audit logging (JSONL) | `mdsa.audit.logger` |
| Validation pipeline | `mdsa.validation.pipeline` |
| Agent declarations (YAML/JSON) | `mdsa.agents.declarations` |
| MCP endpoint registry and health check (no tool calls yet) | `mdsa.mcp.registry` |
| FastAPI monitoring dashboard | `mdsa.ui.dashboard.app` |
| Async batch execution | `mdsa.async_.manager` |
| Encrypted API key storage | `mdsa.tools.encryption` |

---

## Testing

```bash
pytest tests/ -v --no-cov
```

GitHub Actions runs the tests on Linux and Windows. They use keyword routing and mocked models, so they need no model download.

Routing benchmark:

```bash
python benchmarks/run.py
```

---

## Roadmap

**v2.2 (next)** — Phase 3 integration: domain specialist model wiring with Ollama, dual knowledge retrieval activation, a sentence-encoder router with calibrated confidence, evaluation on public intent datasets, and end-to-end benchmarks.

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
├── integrations/        # Ollama adapter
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
  version   = {2.1.1},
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
