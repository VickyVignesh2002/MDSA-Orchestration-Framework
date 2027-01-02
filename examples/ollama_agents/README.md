# MDSA Ollama Agents Demo

3 domains · 6 agents · Ollama backend · benchmark suite

---

## What this demo contains

| File | Purpose |
|---|---|
| `agents.yaml` | 6 declarative agent specs (name, domain, model, tools, policy) |
| `demo.py` | Interactive demo — routes 6 queries, optionally generates responses via Ollama |
| `benchmark.py` | 45-query benchmark (15 per domain) — reports accuracy, latency, misclassifications |
| `benchmark_results.json` | Saved output of last benchmark run |

---

## Domains & Agents

| Agent | Domain | Specialty |
|---|---|---|
| `medical_coder` | medical | ICD-10 / CPT coding |
| `clinical_advisor` | medical | Diagnosis, treatment, prescriptions |
| `finance_analyst` | finance | Financial analysis, tax, budgeting |
| `billing_agent` | finance | Invoices, payments, expense tracking |
| `it_troubleshooter` | it_support | System errors, network, debugging |
| `security_analyst` | it_support | Security incidents, access control, SSL |

---

## Prerequisites

```powershell
pip install mdsa-framework requests pyyaml
```

For Ollama generation (optional — demo runs without it):
```powershell
# Install Ollama: https://ollama.com/download
ollama serve
ollama pull llama3.2:3b-instruct-q4_0   # ~2 GB download
```

---

## How to Run

All commands from the project root:

```
j:\ME CSE\Sem III\Research Paper\MDSA Orcherstartion Framework\MDSA\version_1\
```

### Option A — Routing only (no Ollama needed)

```powershell
python examples/ollama_agents/demo.py --routing-only
```

Shows: agent table, routing results for 6 queries, summary stats.

### Option B — Full demo with Ollama generation

```powershell
# 1. Start Ollama in a separate terminal
ollama serve

# 2. Run demo (auto-detects Ollama)
python examples/ollama_agents/demo.py
```

Shows: everything from Option A **plus** a 2-3 sentence response from the
assigned agent for each query.

### Option C — Benchmark (45 queries, accuracy + latency)

```powershell
python examples/ollama_agents/benchmark.py
```

Output:
```
Domain          Correct  Total   Accuracy   Median ms   Mean ms
-----------------------------------------------------------------
medical              15     15     100.0%        7.61      7.70
finance              15     15     100.0%        7.40      7.71
it_support           15     15     100.0%        7.61      7.61
-----------------------------------------------------------------
OVERALL              45     45     100.0%        7.61      7.67
```

Results are saved to `examples/ollama_agents/benchmark_results.json`.

---

## How MDSA Routes Queries to Agents

```
User Query
    │
    ▼
MDSA IntentRouter (TinyBERT or keywords)
    ├── "ICD-10 code for diabetes"   → medical    → medical_coder
    ├── "SSL cert expired on portal" → it_support → security_analyst
    └── "Calculate tax on revenue"   → finance    → finance_analyst
    │
    ▼
Agent Declaration (loaded from agents.yaml)
    - name, domain, model, tools, policy
    │
    ▼
Ollama (if running) → llama3.2:3b-instruct-q4_0
    │
    ▼
Response
```

Agent selection within a domain uses keyword rules:
- `security_analyst` is selected for IT queries containing: password, login, ssl, unauthorized, breach, access, vulnerability
- `medical_coder` is selected for medical queries containing: ICD, CPT, code, diagnosis
- `billing_agent` is selected for finance queries containing: invoice, payment, bill, charge
- All other cases → first declared agent for the domain

---

## Routing backend

Routing uses TinyBERT, which is downloaded (about 290 MB) on first use. To use
keyword routing instead:

```powershell
$env:MDSA_DISABLE_TINYBERT = "1"
python examples/ollama_agents/demo.py
```

The demo queries were written together with the domain keywords, so the demo's
routing score says little about accuracy on real queries. See
[benchmarks/README.md](../../benchmarks/README.md) for measured results.

## Connecting to the dashboard

Set the same `MDSA_SERVICE_KEY` for the dashboard and this app. Without it the
dashboard rejects request tracking and knowledge-base searches.

---

## Files created by running the demo

```
examples/ollama_agents/
    benchmark_results.json   ← benchmark output (overwritten each run)
    mdsa_audit.jsonl         ← audit log (created in project root)
```
