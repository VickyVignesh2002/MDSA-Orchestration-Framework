# MDSA 2.1.1 release notes

2.1.1 fixes security and routing defects in 2.1.0. Upgrading is recommended for anyone
running the dashboard. The full list is in [CHANGELOG.md](CHANGELOG.md).

## Before you upgrade

1. **Applications that report to the dashboard need a key.** Generate one with
   `openssl rand -hex 32`, then set it as `MDSA_SERVICE_KEY` for the dashboard and for
   each application. Without it the dashboard answers 401. Knowledge-base searches
   (`POST /api/rag/query`) must also send their parameters as a JSON body.
2. **Python 3.13 users get TinyBERT routing**, which downloads about 290 MB on first use.
   Set `MDSA_DISABLE_TINYBERT=1` to stay on keyword routing, which scored higher in our
   [benchmark](benchmarks/README.md).
3. **Fewer queries are escalated in keyword mode.** A query that clearly matches one
   domain is now answered. Code that relied on everything being escalated will behave
   differently.
4. **Save tool API keys again** if you never set `MDSA_ENCRYPTION_KEY`. Keys saved by
   2.1.0 were encrypted with a default key that is public.

If a 2.1.0 dashboard was reachable by other people, assume they could read the queries it
recorded.

## Withdrawn figures

Earlier release notes and documentation listed accuracy, latency, memory and cost figures
and comparisons with LangChain, AutoGen and CrewAI. No measurements in this repository
support them, so they have been removed. Please do not cite them. Current results, with
the script and data to reproduce them, are in [benchmarks/README.md](benchmarks/README.md).

## Status

MDSA is a research preview. It has not been load-tested or independently
security-reviewed.
