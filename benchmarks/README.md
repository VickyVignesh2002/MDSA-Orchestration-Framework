# Routing benchmark

Measures how often each router picks the labelled domain, and how long classification takes.

```bash
pip install -e .
python benchmarks/run.py                      # routers shipped with MDSA
python benchmarks/run.py --routers keyword    # no model download
python benchmarks/run.py --routers keyword tinybert minilm minilm+keywords --save
```

The full run takes about a minute once the models are downloaded. `--save` writes
`results/v<version>/routing.json` with the version, platform, domain list and
per-domain scores for every row.

## Results for 2.1.1

Accuracy with the 95% confidence interval in brackets. Query counts are in the column headings.

**Four specialist domains**

| Router | Medical (64) | E-commerce (160) | HR (160) |
|---|---:|---:|---:|
| Keyword | 79.7% (68-88) | 73.8% (66-80) | 70.6% (63-77) |
| TinyBERT + keyword override | 60.9% (49-72) | 45.0% (38-53) | 53.8% (46-61) |
| MiniLM, descriptions * | 87.5% (77-94) | 77.5% (70-83) | 83.8% (77-89) |
| MiniLM, descriptions + keywords * | 93.8% (85-98) | 81.2% (74-86) | 88.1% (82-92) |

**The same four domains plus the catch-all `general`**, which `MDSA()` registers by default.
No query is labelled `general`, so every query sent there counts as wrong.

| Router | Medical (64) | E-commerce (160) | HR (160) |
|---|---:|---:|---:|
| Keyword | 79.7% (68-88) | 63.8% (56-71) | 68.1% (61-75) |
| TinyBERT + keyword override | 48.4% (37-60) | 25.6% (20-33) | 24.4% (18-32) |
| MiniLM, descriptions * | 87.5% (77-94) | 77.5% (70-83) | 83.1% (77-88) |
| MiniLM, descriptions + keywords * | 90.6% (81-96) | 76.9% (70-83) | 83.8% (77-89) |

\* Experimental baseline (`all-MiniLM-L6-v2`), not part of the package yet.

**Queries answered at the default 0.85 confidence threshold.** The rest are escalated for review.

| Router | Domains | Medical (64) | E-commerce (160) | HR (160) |
|---|---|---:|---:|---:|
| Keyword | 4 | 48 answered, 98% right | 111 answered, 86% right | 106 answered, 98% right |
| Keyword | 4 + general | 48 answered, 98% right | 113 answered, 85% right | 108 answered, 96% right |
| TinyBERT | 4 | 52 answered, 63% right | 70 answered, 46% right | 87 answered, 66% right |
| TinyBERT | 4 + general | 62 answered, 50% right | 121 answered, 28% right | 142 answered, 26% right |

**Classification time**, median per query: keyword 0.004-0.011 ms, TinyBERT 13-17 ms,
MiniLM 6-11 ms. Measured on a 12th-generation Intel laptop CPU with Python 3.13, after
warm-up. Model loading and answer generation are not included.

## What the results mean

- TinyBERT, used here without fine-tuning, routes less accurately than plain keywords on
  all three sets, and its confidence score does not separate right from wrong answers.
  Keyword routing (`MDSA_DISABLE_TINYBERT=1`) is the better choice in this release.
- A general-purpose sentence encoder scores higher than both, so the errors are not
  inherent to the queries. Making it the default router is planned for 2.2.

## Limits

- The sets are small, written for this project, and labelled by one source. The queries
  often contain the domain keywords, which favours keyword routing.
- The keyword confidence levels were chosen using these same queries, so the "answered"
  figures for keyword routing are optimistic. They need checking on unseen data.
- No public dataset has been used yet, and nothing here measures answer quality,
  retrieval, or end-to-end latency.

## Earlier results

`results/v1.0.0` and `results/v2.1.0` are kept as published. Do not compare them with each
other: v1.0.0 measured TinyBERT with four domains, while v2.1.0 measured keyword routing
with five, and its latency covers the whole request instead of classification alone.
