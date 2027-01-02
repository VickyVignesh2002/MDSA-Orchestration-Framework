# E-commerce Assistant Example

Demonstrates MDSA framework's domain-agnostic capability for e-commerce industry.

## Overview

This example shows how to use MDSA for e-commerce customer service with four specialized domains:

- **product_catalog**: Product search, recommendations, specifications
- **shopping_cart**: Checkout, pricing, discounts, payment
- **order_management**: Order tracking, returns, refunds, shipping
- **customer_service**: Account management, policies, support

## Benchmark Results

With these four domains plus the default `general` domain, keyword routing picked the right domain for 64% of 160 labelled queries and TinyBERT for 26%. Set `MDSA_DISABLE_TINYBERT=1` to use keyword routing. See [benchmarks/README.md](../../benchmarks/README.md) for the method and limits.

## Quick Start

### 1. Install Dependencies

```bash
pip install -e ../../  # Install MDSA framework
```

### 2. Initialize Knowledge Base

```bash
python knowledge_base/init_knowledge_base.py
```

This populates the Global and Local RAG systems with e-commerce knowledge.

### 3. Run the Assistant

```bash
python workflows/ecommerce_assistant.py
```

### 4. Try Sample Queries

```
User: Show me running shoes under $100
→ Routes to: product_catalog
→ Uses: Product catalog RAG + recommendations

User: Apply coupon code SAVE20
→ Routes to: shopping_cart
→ Uses: Promotions RAG + pricing logic

User: Track my order #12345
→ Routes to: order_management
→ Uses: Order tracking RAG + shipping info

User: Reset my password
→ Routes to: customer_service
→ Uses: Account management RAG + support
```

## Architecture

```
User Query
    │
    ▼
┌─────────────────────┐
│  MDSA Router        │  ← TinyBERT (67M params)
│  12.79ms latency    │     Semantic classification
└──────────┬──────────┘
           │
    ┌──────┴──────┬──────────┬───────────┐
    │             │          │           │
    ▼             ▼          ▼           ▼
┌─────────┐  ┌─────────┐  ┌──────┐  ┌─────────┐
│Product  │  │Shopping │  │Order │  │Customer │
│Catalog  │  │Cart     │  │Mgmt  │  │Service  │
└────┬────┘  └────┬────┘  └───┬──┘  └────┬────┘
     │            │            │          │
     ▼            ▼            ▼          ▼
┌─────────────────────────────────────────────┐
│        Local RAG (Domain-Specific)          │
│  - Product DB    - Pricing    - Tracking    │
│  - Specs         - Promos     - Returns     │
└─────────────────┬───────────────────────────┘
                  │
                  ▼
      ┌──────────────────────┐
      │   Global RAG         │
      │ (Shared Knowledge)   │
      │  - Policies          │
      │  - FAQ               │
      │  - Company Info      │
      └──────────────────────┘
```

## Domain Configuration

### Product Catalog Domain
**Description**: Product search, recommendations, specifications
**Keywords**: product, search, find, show, recommend, best, specs, stock
**Use Cases**:
- Product discovery
- Specification lookup
- Inventory checking
- Recommendations

### Shopping Cart Domain
**Description**: Checkout, pricing, discounts, payment
**Keywords**: cart, checkout, price, discount, coupon, payment, total, tax
**Use Cases**:
- Cart management
- Apply promotions
- Checkout flow
- Payment processing

### Order Management Domain
**Description**: Order tracking, returns, refunds, shipping
**Keywords**: order, track, return, refund, cancel, delivery, shipping, package
**Use Cases**:
- Order status
- Returns/refunds
- Shipping updates
- Order modifications

### Customer Service Domain
**Description**: Account management, policies, support
**Keywords**: support, help, account, policy, contact, service, reset, update
**Use Cases**:
- Account issues
- Policy questions
- General support
- FAQ

## Knowledge Base Structure

```
knowledge_base/
├── global/
│   ├── company_policies.txt
│   ├── shipping_info.txt
│   ├── return_policy.txt
│   └── faq.txt
└── local/
    ├── product_catalog/
    │   ├── product_database.txt
    │   └── specifications.txt
    ├── shopping_cart/
    │   ├── pricing_rules.txt
    │   └── promotions.txt
    ├── order_management/
    │   ├── tracking_info.txt
    │   └── returns_process.txt
    └── customer_service/
        ├── account_help.txt
        └── support_guides.txt
```

## Customization

### Add New Domain

```python
from mdsa import MDSA

mdsa = MDSA()

mdsa.register_domain(
    "loyalty_program",
    "Customer rewards, points, and membership benefits",
    ["rewards", "points", "loyalty", "membership", "benefits"]
)
```

### Add Knowledge

```python
# Global knowledge (shared across domains)
mdsa.dual_rag.add_to_global(
    content="Free shipping on orders over $50",
    tags=["shipping", "policy"]
)

# Domain-specific knowledge
mdsa.dual_rag.add_to_local(
    domain_id="product_catalog",
    content="Running shoes: Nike, Adidas, New Balance available",
    metadata={"category": "footwear"}
)
```

## Integration

### Web API

```python
from fastapi import FastAPI
from mdsa import MDSA

app = FastAPI()
mdsa = MDSA()

@app.post("/chat")
async def chat(query: str):
    result = mdsa.process_request(query)
    return {
        "domain": result["metadata"]["domain"],
        "response": result.get("response"),
        "context": result.get("rag_context", [])
    }
```

### Chatbot UI

See `workflows/ecommerce_assistant.py` for a complete interactive chatbot.

## Next Steps

1. Run the benchmark from the repository root: `python benchmarks/run.py --datasets ecommerce`
2. Populate knowledge base with your product data
3. Customize domains for your use case
4. Deploy as web service or chatbot
5. Monitor and optimize based on your metrics

## Support

- [MDSA Documentation](../../README.md)
- [Benchmark Results](../../benchmarks/README.md)
- [Issue Tracker](https://github.com/VickyVignesh2002/MDSA-Orchestration-Framework/issues)

---

**Industry**: E-commerce
**License**: Apache 2.0