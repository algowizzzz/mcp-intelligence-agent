# platform

The shared web application: catalogue, runs, approvals, schedules, users, audit.
Holds no target-system passwords — that is the product's security wedge.

Full documentation is in [`../knowledge-base/`](../knowledge-base/README.md) —
start with [Product](../knowledge-base/01-product.md) and
[Web application](../knowledge-base/04-web-app.md).

```bash
../browser-node/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
../browser-node/.venv/bin/python tests/run_suite.py    # all 5 suites, 76 tests
```
