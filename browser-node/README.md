# browser-node

The machine-local service. Drives the user's own Chrome over CDP: runs recipes,
records new ones, and hosts the free-flow assistant. Binds to `127.0.0.1` only.

Full documentation is in [`../knowledge-base/`](../knowledge-base/README.md) —
start with [Architecture](../knowledge-base/02-architecture.md) and
[Authoring automations](../knowledge-base/05-authoring-automations.md).

```bash
bash scripts/launch-chrome.sh                                            # the browser
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 3003    # the service
```
