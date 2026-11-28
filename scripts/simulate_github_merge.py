"""Simulate GitHub calling the webhook for a merged PR (signed exactly like GitHub does).

Usage: .venv/bin/python scripts/simulate_github_merge.py [--payload seed/demo/github_pr_merged.json]
                                                          [--base-url http://localhost:8000]
Needs GITHUB_WEBHOOK_SECRET in .env (the same value you would paste into GitHub's webhook settings).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import settings  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", default=str(ROOT / "seed/demo/github_pr_merged.json"))
    ap.add_argument("--base-url", default="http://localhost:8000")
    args = ap.parse_args()
    if not settings.github_webhook_secret:
        sys.exit("Set GITHUB_WEBHOOK_SECRET in .env first.")
    body = Path(args.payload).read_bytes()
    sig = "sha256=" + hmac.new(settings.github_webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-GitHub-Event": "pull_request",
               "X-GitHub-Delivery": str(uuid.uuid4()), "X-Hub-Signature-256": sig}
    r = httpx.post(f"{args.base_url}/v1/webhooks/github", content=body, headers=headers, timeout=30)
    print(r.status_code, json.dumps(r.json(), indent=2))
    pr = json.loads(body)["pull_request"]
    print(f"\nSent merged PR #{pr['number']}: {pr['title']}")
    print("Next: approve the extracted code note in the portal (Ingest & Approvals) as head_eng or the founder,")
    print("then re-ask the Lua contractor's shop-code question and see the new price rules.")


if __name__ == "__main__":
    main()
