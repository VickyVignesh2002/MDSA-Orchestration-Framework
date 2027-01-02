"""
Routing benchmark for MDSA.

    python benchmarks/run.py                      # all datasets, shipped routers
    python benchmarks/run.py --routers keyword    # no model download
    python benchmarks/run.py --save               # write results/v<version>/routing.json

Every router sees the same domains in the same order, so rows with the same
dataset and domain count are comparable. Only classification is timed.
"""

import argparse
import functools
import json
import logging
import math
import platform
import statistics
import sys
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from mdsa import __version__  # noqa: E402
from mdsa.core.router import IntentRouter  # noqa: E402

THRESHOLD = 0.85  # default orchestrator confidence threshold
DATASETS = ("medical", "ecommerce", "hr")
# "minilm" is an experimental baseline and is not part of the package yet.
ROUTERS = ("keyword", "tinybert", "minilm", "minilm+keywords")

# The catch-all that MDSA() registers on its own. Adding it gives the
# "4 + general" setting, in which no query is labelled "general".
GENERAL = {
    "name": "general",
    "description": "General assistant domain for unmatched requests",
    "keywords": ["help", "question", "general", "information", "support"],
}


@functools.lru_cache(maxsize=None)
def load_minilm():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer("all-MiniLM-L6-v2", device="cpu")


@functools.lru_cache(maxsize=None)
def load_tinybert():
    router = IntentRouter()
    router.register_domain("warm-up", "warm-up")
    router.classify("warm-up")
    if router.backend != "tinybert":
        sys.exit("TinyBERT could not be loaded; refusing to report keyword results as TinyBERT.")
    return router.model, router.tokenizer


def build_router(kind, domains):
    """Return a function mapping a query to (domain, confidence or None)."""
    if kind.startswith("minilm"):
        model = load_minilm()
        texts = [d["description"] for d in domains]
        if kind == "minilm+keywords":
            texts = [f"{d['description']}. {', '.join(d['keywords'])}" for d in domains]
        vectors = model.encode(texts, normalize_embeddings=True)

        def classify(query):
            scores = vectors @ model.encode(query, normalize_embeddings=True)
            return domains[int(scores.argmax())]["name"], None

        return classify

    router = IntentRouter()
    for d in domains:
        router.register_domain(d["name"], d["description"], d["keywords"])
    if kind == "keyword":
        return router._classify_keywords
    router.model, router.tokenizer = load_tinybert()
    router._model_loaded = True
    return router.classify


def wilson(k, n, z=1.96):
    """95% confidence interval for a proportion, in percent."""
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round(100 * (centre + s * half) / (1 + z * z / n), 1) for s in (-1, 1)]


def per_domain(labels, predicted):
    out = {}
    for name in sorted(set(labels)):
        hit = sum(a == b == name for a, b in zip(labels, predicted))
        recall = hit / labels.count(name)
        precision = hit / predicted.count(name) if name in predicted else 0.0
        f1 = 2 * precision * recall / (precision + recall) if hit else 0.0
        out[name] = {k: round(100 * v, 1) for k, v in
                     (("precision", precision), ("recall", recall), ("f1", f1))}
    return out


def evaluate(kind, dataset, with_general):
    data = json.loads((HERE / "data" / f"{dataset}.json").read_text(encoding="utf8"))
    domains = data["domains"] + ([GENERAL] if with_general else [])
    classify = build_router(kind, domains)
    queries = [q["query"] for q in data["queries"]]
    labels = [q["domain"] for q in data["queries"]]

    classify(queries[0])  # exclude one-off setup from the timings
    predictions, latencies = [], []
    for query in queries:
        start = time.perf_counter()
        predictions.append(classify(query))
        latencies.append((time.perf_counter() - start) * 1000)

    predicted = [name for name, _ in predictions]
    correct = sum(a == b for a, b in zip(labels, predicted))
    row = {
        "dataset": dataset,
        "router": kind,
        "domains": [d["name"] for d in domains],
        "queries": len(queries),
        "correct": correct,
        "accuracy": round(100 * correct / len(queries), 2),
        "accuracy_ci95": wilson(correct, len(queries)),
        "latency_ms_median": round(statistics.median(latencies), 4),
        "latency_ms_p95": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 4),
        "per_domain": per_domain(labels, predicted),
    }
    if predictions[0][1] is not None:
        answered = [name == label for (name, conf), label in zip(predictions, labels) if conf >= THRESHOLD]
        row["answered"] = len(answered)
        row["answered_correct"] = sum(answered)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--routers", nargs="+", choices=ROUTERS, default=["keyword", "tinybert"])
    parser.add_argument("--datasets", nargs="+", choices=DATASETS, default=list(DATASETS))
    parser.add_argument("--save", action="store_true", help="write results/v<version>/routing.json")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)

    rows = []
    print(f"{'dataset':10} {'domains':12} {'router':16} {'accuracy':>9}  {'95% CI':13} {'answered':>9} {'right':>6} {'median ms':>10}")
    for dataset in args.datasets:
        for with_general in (False, True):
            for kind in args.routers:
                row = evaluate(kind, dataset, with_general)
                rows.append(row)
                low, high = row["accuracy_ci95"]
                answered = f"{row['answered']}/{row['queries']}" if "answered" in row else "-"
                right = f"{100 * row['answered_correct'] / row['answered']:.0f}%" if row.get("answered") else "-"
                print(f"{dataset:10} {'4 + general' if with_general else '4':12} {kind:16} "
                      f"{row['accuracy']:8.2f}%  {low:5.1f}-{high:<5.1f}   {answered:>9} {right:>6} "
                      f"{row['latency_ms_median']:10.3f}", flush=True)

    if args.save:
        out = HERE / "results" / f"v{__version__}" / "routing.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "mdsa_version": __version__,
            "date": date.today().isoformat(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor(),
            "confidence_threshold": THRESHOLD,
            "results": rows,
        }, indent=1) + "\n", encoding="utf8")
        print(f"Saved {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
