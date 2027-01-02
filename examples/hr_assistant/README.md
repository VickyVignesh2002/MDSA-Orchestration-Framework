# HR Assistant Example

Demonstrates MDSA framework's domain-agnostic capability for Human Resources industry.

## Overview

Four specialized HR domains:
- **recruitment**: Job postings, applications, interviews, hiring
- **onboarding**: New hire documentation, orientation, training
- **benefits**: Health insurance, 401k, PTO, perks
- **payroll**: Salary, taxes, deductions, compensation

## Benchmark Results

With these four domains plus the default `general` domain, keyword routing picked the right domain for 68% of 160 labelled queries and TinyBERT for 24%. Set `MDSA_DISABLE_TINYBERT=1` to use keyword routing. See [benchmarks/README.md](../../benchmarks/README.md) for the method and limits.

## Quick Start

```bash
# Run the assistant
python workflows/hr_assistant.py
```

## Sample Queries

```
User: Post a job opening for software engineer
→ Routes to: recruitment

User: Send welcome email to new hire
→ Routes to: onboarding

User: Enroll in health insurance
→ Routes to: benefits

User: View my pay stub
→ Routes to: payroll
```

---

**Industry**: Human Resources
**License**: Apache 2.0
