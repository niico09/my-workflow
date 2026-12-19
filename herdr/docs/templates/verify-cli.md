# Per-repository verify CLI

Add a deterministic command that exercises real user flows through a browser (for example,
Playwright/CDP) or real API calls. It must write evidence under `.herdr/verify`, print a
short result, and exit non-zero when a required flow fails. Keep generated artifacts out of
git:

```gitignore
.herdr/verify/
```

Declare the command in the repository's `flow.json` entry:

```json
{
  "verify": {
    "cmd": ["python3", "scripts/verify.py"],
    "feature_map": "docs/feature-map.md",
    "artifacts_dir": ".herdr/verify",
    "timeout_s": 300,
    "mode": "required"
  }
}
```

`feature_map` and `artifacts_dir` are repository-relative paths. `mode` is `required` or
`warn`; `timeout_s` bounds the command, and on timeout its whole process group (browsers,
dev servers it started) is killed. Only files written during the run are listed as its
artifacts; older ones in `artifacts_dir` are kept but never reported for a new diff. Copy `feature-map.md` as the starting point for the
feature map.

## Minimal real-API example

Save as `scripts/verify.py`, start the application locally, then run
`VERIFY_BASE_URL=http://127.0.0.1:8000 python3 scripts/verify.py`:

```python
import json
import os
from pathlib import Path
from urllib.request import urlopen

artifacts = Path(".herdr/verify")
artifacts.mkdir(parents=True, exist_ok=True)
url = os.environ.get("VERIFY_BASE_URL", "http://127.0.0.1:8000") + "/health"
result = {"check": "health", "url": url, "ok": False}

try:
    with urlopen(url, timeout=10) as response:
        result["status"] = response.status
        result["ok"] = response.status == 200
except OSError as exc:
    result["error"] = str(exc)

(artifacts / "health.json").write_text(json.dumps(result, indent=2) + "\n")
print(f"health: {'ok' if result['ok'] else 'fail'}")
raise SystemExit(0 if result["ok"] else 1)
```

Extend this command with one check per feature-map flow. Browser checks can save screenshots
and videos in the same artifact directory; API checks can save sanitized JSON or logs.

After `herdr-flow precheck`, the flow state stores a redacted summary with check outcomes and
up to 50 sorted artifact paths. Delivery prompts include these outcomes and paths in a
`Verification` section so they can be copied into the PR body. Artifact contents stay local;
review them before sharing them separately.
