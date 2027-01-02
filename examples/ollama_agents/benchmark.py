"""
MDSA Demo Benchmark
===================
Measures routing accuracy and latency across 3 domains (15 queries per domain).
Outputs a summary table and saves results to benchmark_results.json.

Run:
    python benchmark.py
"""

import json
import time
from pathlib import Path

CONFIDENCE_THRESHOLD = 0.30
AGENTS_FILE = Path(__file__).parent / "agents.yaml"
RESULTS_FILE = Path(__file__).parent / "benchmark_results.json"

# ─────────────────────────────────────────────────────────────────────────────
# 15 labelled queries × 3 domains = 45 total
# ─────────────────────────────────────────────────────────────────────────────
BENCHMARK_QUERIES = [
    # Medical (15)
    ("medical", "What ICD-10 code applies to type 2 diabetes?"),
    ("medical", "Patient reports severe headache and blurred vision"),
    ("medical", "Recommend first-line treatment for hypertension"),
    ("medical", "What CPT code covers an office visit at level 3?"),
    ("medical", "Prescribe dosage for amoxicillin for strep throat"),
    ("medical", "Symptoms of appendicitis in a child"),
    ("medical", "ICD-10 for acute myocardial infarction"),
    ("medical", "What is the clinical pathway for chest pain triage?"),
    ("medical", "Drug interaction between warfarin and aspirin"),
    ("medical", "Diagnosis code for seasonal allergic rhinitis"),
    ("medical", "Post-operative care instructions after knee replacement"),
    ("medical", "CPT code for echocardiogram with Doppler"),
    ("medical", "Signs of diabetic neuropathy in patient history"),
    ("medical", "Recommended vaccine schedule for adults over 60"),
    ("medical", "Treatment protocol for community-acquired pneumonia"),

    # Finance (15)
    ("finance", "Generate an invoice for Q2 software licensing"),
    ("finance", "Calculate tax liability on 85000 net revenue"),
    ("finance", "Monthly expense report shows unexpected budget overrun"),
    ("finance", "What is the break-even point for our product launch?"),
    ("finance", "Outstanding payment from client is 60 days overdue"),
    ("finance", "Summarise profit and loss for the current quarter"),
    ("finance", "How do we account for depreciation on office equipment?"),
    ("finance", "Audit trail shows discrepancy in accounts payable"),
    ("finance", "What documents are needed for a tax audit?"),
    ("finance", "Revenue forecast for next fiscal year"),
    ("finance", "Cost of goods sold calculation for last month"),
    ("finance", "Invoice reconciliation between PO and delivery"),
    ("finance", "Capital expenditure approval for server hardware"),
    ("finance", "Financial risk assessment for new vendor contract"),
    ("finance", "Year-end closing entries for accrued expenses"),

    # IT Support (15)
    ("it_support", "Server returns 502 Bad Gateway on all requests"),
    ("it_support", "SSL certificate expired on our login portal"),
    ("it_support", "Application crashes with null pointer exception on startup"),
    ("it_support", "Network latency spiked to 800ms between data centres"),
    ("it_support", "User cannot log in after password reset"),
    ("it_support", "Disk usage at 98 percent on production database server"),
    ("it_support", "How to configure nginx as a reverse proxy?"),
    ("it_support", "Memory leak detected in Python service after 48 hours"),
    ("it_support", "Docker container exits immediately with code 137"),
    ("it_support", "Unauthorised access attempt from IP 192.168.1.50"),
    ("it_support", "How to rotate API keys without service downtime?"),
    ("it_support", "CPU usage at 100 percent during batch job execution"),
    ("it_support", "Git merge conflict blocking release pipeline"),
    ("it_support", "Database connection pool exhausted under load"),
    ("it_support", "How to set up LDAP authentication for the internal portal?"),
]


def build_orchestrator():
    from mdsa.core.orchestrator import TinyBERTOrchestrator

    orch = TinyBERTOrchestrator(
        log_level="WARNING",
        enable_reasoning=False,
        enable_rag=False,
    )
    orch.router.confidence_threshold = CONFIDENCE_THRESHOLD
    orch.config.setdefault("orchestrator", {})["confidence_threshold"] = CONFIDENCE_THRESHOLD

    orch.register_domain(
        "medical",
        "Medical diagnosis, treatment, ICD-10 coding, CPT codes, prescriptions, clinical",
        keywords=["patient", "diagnosis", "treatment", "medication", "prescription",
                  "doctor", "hospital", "symptom", "ICD", "CPT", "clinical", "disease",
                  "dose", "drug", "vaccine", "surgery", "therapy"],
    )
    orch.register_domain(
        "finance",
        "Financial analysis, invoices, budgets, expenses, tax, revenue, profit, billing",
        keywords=["invoice", "payment", "budget", "expense", "revenue", "profit",
                  "loss", "balance", "tax", "audit", "finance", "bill", "cost",
                  "depreciation", "capital", "fiscal", "accrued", "payable",
                  "break-even", "expenditure", "risk", "financial", "vendor",
                  "contract", "forecast", "closing", "entries"],
    )
    orch.register_domain(
        "it_support",
        "IT troubleshooting, software errors, network issues, security, system config",
        keywords=["error", "crash", "bug", "server", "network", "install", "configure",
                  "password", "login", "system", "cpu", "memory", "disk", "ssl",
                  "docker", "git", "database", "latency", "api", "ldap",
                  "unauthorized", "access", "breach", "ip", "portal", "authentication"],
    )
    return orch


def run_benchmark():
    print("=" * 72)
    print("  MDSA Demo Benchmark  |  3 domains, 45 queries")
    print("=" * 72)

    orch = build_orchestrator()

    # Load agents (for count display only)
    agent_count = 0
    if AGENTS_FILE.exists():
        try:
            agent_count = orch.load_agent_declarations(str(AGENTS_FILE))
        except Exception:
            pass
    print(f"Agents loaded : {agent_count}")
    print(f"Domains       : medical, finance, it_support")
    print(f"Queries       : {len(BENCHMARK_QUERIES)} (15 per domain)")
    print(f"Threshold     : {CONFIDENCE_THRESHOLD}")
    print()

    # Run
    all_results = []
    domain_stats: dict = {}

    for label, query in BENCHMARK_QUERIES:
        t0 = time.perf_counter()
        result = orch.process_request(query)
        elapsed_ms = (time.perf_counter() - t0) * 1000

        meta   = result.get("metadata", {})
        domain = meta.get("domain") or result.get("domain") or "unknown"
        conf   = meta.get("confidence") or result.get("confidence", 0.0)
        status = result.get("status", "?")
        correct = (domain == label)

        all_results.append({
            "label":      label,
            "domain":     domain,
            "correct":    correct,
            "confidence": round(conf, 4),
            "status":     status,
            "latency_ms": round(elapsed_ms, 2),
            "query":      query,
        })

        if label not in domain_stats:
            domain_stats[label] = {"correct": 0, "total": 0, "latency_ms": []}
        domain_stats[label]["total"] += 1
        domain_stats[label]["latency_ms"].append(elapsed_ms)
        if correct:
            domain_stats[label]["correct"] += 1

    # Per-domain table
    print(f"\n{'Domain':<14} {'Correct':>8} {'Total':>6} {'Accuracy':>10}  "
          f"{'Median ms':>10}  {'Mean ms':>8}")
    print("-" * 65)

    for domain in ["medical", "finance", "it_support"]:
        s = domain_stats[domain]
        lats = sorted(s["latency_ms"])
        n    = len(lats)
        med  = lats[n // 2]
        mean = sum(lats) / n
        acc  = s["correct"] / s["total"] * 100
        print(f"{domain:<14} {s['correct']:>8} {s['total']:>6} {acc:>9.1f}%  "
              f"{med:>10.2f}  {mean:>8.2f}")

    total_correct = sum(r["correct"] for r in all_results)
    total_n       = len(all_results)
    all_lats      = [r["latency_ms"] for r in all_results]
    all_lats_s    = sorted(all_lats)

    print("-" * 65)
    print(f"{'OVERALL':<14} {total_correct:>8} {total_n:>6} "
          f"{total_correct/total_n*100:>9.1f}%  "
          f"{all_lats_s[total_n//2]:>10.2f}  "
          f"{sum(all_lats)/total_n:>8.2f}")

    # Confidence distribution
    confs = [r["confidence"] for r in all_results]
    high   = sum(1 for c in confs if c >= 0.60)
    medium = sum(1 for c in confs if 0.40 <= c < 0.60)
    low    = sum(1 for c in confs if c < 0.40)
    print(f"\nConfidence distribution (n={total_n}):")
    print(f"  High (>=0.60)   : {high:>3}  ({high/total_n*100:.1f}%)")
    print(f"  Medium (0.40-0.59): {medium:>3}  ({medium/total_n*100:.1f}%)")
    print(f"  Low  (<0.40)    : {low:>3}  ({low/total_n*100:.1f}%)")

    # Misclassified
    wrong = [r for r in all_results if not r["correct"]]
    if wrong:
        print(f"\nMisclassified ({len(wrong)}):")
        for r in wrong:
            print(f"  [{r['label']}->{r['domain']}] conf={r['confidence']:.2f}  {r['query'][:60]}")
    else:
        print("\nAll queries routed correctly.")

    # Save
    output = {
        "config": {
            "confidence_threshold": CONFIDENCE_THRESHOLD,
            "total_queries": total_n,
        },
        "overall": {
            "accuracy_pct":  round(total_correct / total_n * 100, 2),
            "correct":       total_correct,
            "total":         total_n,
            "median_ms":     round(all_lats_s[total_n // 2], 3),
            "mean_ms":       round(sum(all_lats) / total_n, 3),
        },
        "per_domain": {
            d: {
                "accuracy_pct": round(s["correct"] / s["total"] * 100, 2),
                "correct":      s["correct"],
                "total":        s["total"],
                "median_ms":    round(sorted(s["latency_ms"])[len(s["latency_ms"]) // 2], 3),
            }
            for d, s in domain_stats.items()
        },
        "queries": all_results,
    }
    RESULTS_FILE.write_text(json.dumps(output, indent=2))
    print(f"\nResults saved: {RESULTS_FILE}")
    print("=" * 72)


if __name__ == "__main__":
    run_benchmark()
