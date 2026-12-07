"""End-to-end smoke test against a running CodeLens deployment.

Registers a project, queues an analysis, waits for a worker to finish it and
checks the results. Standard library only, so it runs anywhere:

    python scripts/smoke_test.py --url http://localhost:8000 --source /projects
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any


def call(base: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        base + path, data=data, method=method, headers={"content-type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = response.read()
        return json.loads(payload) if payload else None


def wait_until_ready(base: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            ready = call(base, "GET", "/health/ready")
            print(f"ready: {ready}")
            return
        except (urllib.error.URLError, ConnectionError) as exc:
            if time.monotonic() > deadline:
                raise SystemExit(f"API not ready after {timeout:.0f}s: {exc}") from exc
            time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--source", default="/projects", help="folder or git URL to analyze")
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    base = args.url.rstrip("/")

    wait_until_ready(base, args.timeout)
    name = f"smoke-{int(time.time())}"
    project = call(base, "POST", "/projects", {"source": args.source, "name": name})
    analysis = call(base, "POST", f"/projects/{project['id']}/analyses")
    print(f"queued analysis {analysis['id']} for {project['source']}")

    deadline = time.monotonic() + args.timeout
    while analysis["status"] in ("pending", "running"):
        if time.monotonic() > deadline:
            print(f"timed out; last state: {analysis}", file=sys.stderr)
            return 1
        time.sleep(1)
        analysis = call(base, "GET", f"/analyses/{analysis['id']}")

    if analysis["status"] != "completed":
        print(f"analysis failed: {analysis['error']}", file=sys.stderr)
        return 1
    summary = analysis["summary"]
    print(
        f"completed by {analysis['worker_id'] or 'worker'} in {analysis['duration_seconds']}s: "
        f"{summary['files']} files, {summary['functions']} functions"
    )
    hotspots = call(base, "GET", f"/analyses/{analysis['id']}/functions?limit=3")
    for fn in hotspots["items"]:
        print(f"  {fn['complexity']:>3}  {fn['qualified_name']}  {fn['path']}")
    if summary["files"] == 0:
        print("no files were analyzed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
