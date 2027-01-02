# MDSA Performance Optimizations

---

## Overview

This document describes three optimizations added in v1.0.0: domain embedding caching, response caching, and request tracking. Their effect on end-to-end latency has not been benchmarked. Routing accuracy and classification latency are measured in [benchmarks/README.md](../benchmarks/README.md).

---

## Fix #1: Domain Embedding Cache

### Problem
Domain embeddings were being recomputed on **every single request**.

### Solution
Precompute and cache domain embeddings once, then reuse them for all subsequent queries.

### Implementation

**File:** `mdsa/core/router.py`

```python
class TinyBERTRouter:
    def __init__(self):
        # Cache infrastructure
        self._domain_embeddings: Dict[str, torch.Tensor] = {}
        self._embeddings_computed = False

    def _precompute_domain_embeddings(self):
        """Precompute embeddings for all domain descriptions."""
        if self._embeddings_computed:
            return

        logger.info(f"Precomputing embeddings for {len(self.domains)} domains...")

        for domain_name, domain_info in self.domains.items():
            embedding = self._get_embedding(domain_info['description'])
            self._domain_embeddings[domain_name] = embedding

        self._embeddings_computed = True

    def _classify_ml(self, query: str):
        # Lazy precomputation on first use
        self._precompute_domain_embeddings()

        # Get query embedding
        query_embedding = self._get_embedding(query)

        # Use cached domain embeddings
        for domain_name in self.domains.keys():
            if domain_name in self._domain_embeddings:
                domain_embedding = self._domain_embeddings[domain_name]
            else:
                # Fallback for new domains
                domain_embedding = self._get_embedding(...)

            similarity = F.cosine_similarity(query_embedding, domain_embedding)
```

---

## Fix #2: Response Caching

### Problem
Identical queries were being processed from scratch every time.

### Solution
Cache responses using MD5 hash of normalized query as key, with FIFO eviction.

### Implementation

**File:** `examples/medical_chatbot/app/enhanced_medical_chatbot_fixed.py`

```python
class MedicalChatbot:
    def __init__(self):
        self.response_cache: Dict[str, Tuple] = {}
        self.MAX_CACHE_SIZE = 100

    def _cache_key(self, message: str) -> str:
        """Generate cache key from normalized message."""
        import hashlib
        normalized = message.lower().strip()
        return hashlib.md5(normalized.encode()).hexdigest()

    def chat(self, message, history):
        # Check cache for repeated queries
        if not message.startswith("/"):
            cache_k = self._cache_key(message)
            if cache_k in self.response_cache:
                cached_history, cached_metadata, cached_rag = self.response_cache[cache_k]
                print(f"[CACHE HIT] Returning cached response")
                return history + cached_history[-2:], cached_metadata, cached_rag

        # Process query normally
        response = self._process_query(message, history)

        # Cache the response with FIFO eviction
        if not message.startswith("/"):
            cache_k = self._cache_key(message)
            self.response_cache[cache_k] = response

            if len(self.response_cache) > self.MAX_CACHE_SIZE:
                oldest_key = next(iter(self.response_cache))
                del self.response_cache[oldest_key]

        return response
```

---

## Fix #3: Request Tracking Integration

### Problem
Dashboard showed static demo data because chatbot and dashboard run separate orchestrator instances with isolated request histories.

### Solution
Create HTTP bridge for chatbot to send tracking data to dashboard in real-time.

### Implementation

**Dashboard (Receiver):**

**File:** `mdsa/ui/dashboard/app.py`

```python
@app.post("/api/requests/track", dependencies=[Depends(require_service_access)])
async def track_request(tracking_data: Dict):
    """Receive request tracking from external apps."""
    global request_history

    request_history.append({
        "timestamp": tracking_data.get("timestamp"),
        "query": tracking_data.get("query"),
        "domain": tracking_data.get("domain"),
        "latency_ms": tracking_data.get("latency_ms"),
        "status": tracking_data.get("status")
    })

    # Limit history size
    if len(request_history) > 1000:
        request_history.pop(0)

    return {"status": "tracked"}
```

**Chatbot (Sender):**

**File:** `examples/medical_chatbot/app/enhanced_medical_chatbot_fixed.py`

```python
def _track_to_dashboard(self, request_data: Dict):
    """Send tracking to dashboard (non-blocking)."""
    def _send():
        try:
            requests.post(
                "http://localhost:9000/api/requests/track",
                json=request_data,
                headers={"X-MDSA-Service-Key": os.getenv("MDSA_SERVICE_KEY", "")},
                timeout=1
            )
        except:
            pass  # Dashboard tracking is optional

    # Send in background thread
    threading.Thread(target=_send, daemon=True).start()

# Called after each query
self._track_to_dashboard({
    "timestamp": datetime.now().isoformat(),
    "query": message,
    "domain": domain,
    "latency_ms": latency_ms,
    "status": "success"
})
```

---

## Testing & Verification

### Automated Tests
Run: `python scripts/manual_dashboard_check.py`

Verifies:
- ✅ Domain embedding cache code present
- ✅ Response cache code present
- ✅ Tracking endpoint implemented
- ✅ Tracking integration present

### Manual Verification

1. **Domain Embedding Cache:**
   ```bash
   # Check logs for precomputation message
   python mdsa/ui/dashboard/app.py
   # Should see: "Precomputing embeddings for 5 domains... computed in XXms"
   ```

2. **Response Cache:**
   ```bash
   # Send same query twice in chatbot
   python examples/medical_chatbot/app/enhanced_medical_chatbot_fixed.py
   # The second query prints "[CACHE HIT]" in the console
   ```

3. **Request Tracking:**
   ```bash
   # With both running:
   # 1. Send chatbot query
   # 2. Check dashboard /monitor page
   # 3. Verify graph shows your query (not demo data)
   ```

---

## Troubleshooting

### Cache Not Working

**Symptom:** Repeated queries are as slow as new ones
**Check:** Look for `[CACHE HIT]` in console logs
**Fix:** Verify `_cache_key()` method exists in chatbot

### Tracking Not Working

**Symptom:** Dashboard shows demo data only
**Check:** Dashboard console for `[Track] Received request from medical-chatbot`
**Fix:** Ensure both dashboard (port 9000) and chatbot (port 7860) are running with the same `MDSA_SERVICE_KEY`

### Memory Issues

**Symptom:** Out of memory errors
**Fix:** Reduce `MAX_CACHE_SIZE` from 100 to 50 or 25

---

## Future Optimizations

1. Async RAG retrieval
2. LRU cache instead of FIFO
3. GPU acceleration
4. Streaming responses
