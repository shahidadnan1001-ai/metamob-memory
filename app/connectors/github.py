"""GitHub webhook connector (HLD 2: "Git webhooks (PRs/commits)" keep per-game code memory current).

POST /v1/webhooks/github
  1. Verify X-Hub-Signature-256 (HMAC-SHA256 of the raw body with GITHUB_WEBHOOK_SECRET).
     No secret configured -> 503 (fail closed: the endpoint is disabled, never unauthenticated).
  2. Only `pull_request` events with action=closed and merged=true are ingested; `ping` -> pong;
     everything else is acknowledged and ignored.
  3. The repo must be in GITHUB_REPO_SCOPES (repo -> game scope). Unknown repos are ignored,
     never guessed.
  4. Duplicate deliveries (same X-GitHub-Delivery) are ignored (GitHub redelivers on timeouts).
  5. The PR (title, body, stats, optionally changed files + trimmed patches) is queued in
     ingestion_queue as source "git_pr" under the GitHub Connector agent identity, and the normal
     write path runs: extract -> conflict-judge -> approval queue.
  6. A PR merged into the repo's DEFAULT branch was already reviewed in GitHub, so code notes and
     tasks for the repo's own game auto-commit (worker.merged_pr_trusted). Anything else Claude
     extracts (another game, decisions, confidential topics) still waits for a human, as do PRs
     merged into any other branch.

Returns 202 quickly (GitHub's webhook timeout is 10 s); processing continues in the background.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.auth.policy import AccessError, resolve_caller
from app.config import settings
from app.db.session import plain_connection
from app.demo_presets import GITHUB_CONNECTOR_ID
from app.llm import LLMUnavailable
from app.write_path import ingest

log = logging.getLogger(__name__)
router = APIRouter()

MAX_PR_TEXT = 20_000      # cap on what one PR contributes to the extractor prompt
MAX_PATCH_PER_FILE = 1_500
MAX_FILES = 40

# Tests flip this to process inline instead of in a background task.
WAIT_FOR_PROCESSING = False


def webhook_secret() -> str:
    return settings.github_webhook_secret


def repo_scopes() -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in settings.github_repo_scopes.split(","):
        repo, _, scope = pair.strip().partition("=")
        if repo and scope:
            out[repo.strip().lower()] = scope.strip()
    return out


def verify_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


async def fetch_pr_files(repo: str, number: int) -> list[dict]:
    """Optional: changed files + trimmed patches via the GitHub API (needs GITHUB_TOKEN).
    Failure is non-fatal: the PR is still ingested from its title/body."""
    if not settings.github_token:
        return []
    url = f"https://api.github.com/repos/{repo}/pulls/{number}/files"
    headers = {"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json"}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(url, headers=headers, params={"per_page": MAX_FILES})
            r.raise_for_status()
            return r.json()[:MAX_FILES]
    except (httpx.HTTPError, ValueError) as e:
        log.warning("could not fetch files for %s#%s: %s", repo, number, e)
        return []


def render_pr(repo: str, scope: str, pr: dict, files: list[dict]) -> str:
    """Plain-text PR summary for the extractor. All PR text is untrusted data; the extraction
    prompt already treats the note as data and ignores instructions inside it."""
    labels = ", ".join(lbl.get("name", "") for lbl in pr.get("labels") or [])
    lines = [
        f"Merged pull request in repository {repo} (MetaMob scope: {scope}).",
        f"PR #{pr.get('number')}: {pr.get('title', '')}",
        f"Author: {(pr.get('user') or {}).get('login', 'unknown')} | merged_at: {pr.get('merged_at')} | "
        f"base: {(pr.get('base') or {}).get('ref', '')}",
        f"Stats: {pr.get('changed_files', '?')} files, +{pr.get('additions', '?')} / -{pr.get('deletions', '?')}"
        + (f" | labels: {labels}" if labels else ""),
        "",
        "Description:",
        (pr.get("body") or "(no description)").strip(),
    ]
    if files:
        lines += ["", "Changed files:"]
        for f in files:
            lines.append(f"- {f.get('filename')} ({f.get('status')}, +{f.get('additions')}/-{f.get('deletions')})")
            patch = (f.get("patch") or "")[:MAX_PATCH_PER_FILE]
            if patch:
                lines += ["```diff", patch, "```"]
    text = "\n".join(lines)
    return text[:MAX_PR_TEXT]


async def _already_seen(workspace_id: str, delivery_id: str) -> bool:
    async with plain_connection() as conn:
        return bool(await conn.fetchval(
            """SELECT 1 FROM ingestion_queue
                WHERE workspace_id = $1 AND source = 'git_pr' AND meta->>'delivery_id' = $2 LIMIT 1""",
            workspace_id, delivery_id))


def _ignored(reason: str, code: int = 202) -> JSONResponse:
    return JSONResponse({"status": "ignored", "reason": reason}, status_code=code)


@router.post("/v1/webhooks/github")
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None),
    x_github_delivery: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
) -> Any:
    secret = webhook_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="GitHub webhook not configured (GITHUB_WEBHOOK_SECRET)")
    body = await request.body()
    if not verify_signature(secret, body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="invalid signature")

    if x_github_event == "ping":
        return {"status": "pong"}
    if x_github_event != "pull_request":
        return _ignored(f"event '{x_github_event}' not handled")
    try:
        event = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="invalid JSON") from None

    pr = event.get("pull_request") or {}
    if event.get("action") != "closed" or not pr.get("merged"):
        return _ignored("only merged pull requests are ingested")
    repo = str((event.get("repository") or {}).get("full_name", "")).lower()
    scope = repo_scopes().get(repo)
    if not scope:
        return _ignored("repository is not mapped to a game scope")
    try:
        number = int(pr.get("number"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="pull_request.number missing") from None

    try:
        caller = await resolve_caller(GITHUB_CONNECTOR_ID)
    except AccessError:
        raise HTTPException(status_code=503, detail="GitHub connector principal missing or expired") from None
    ws = caller.grants.workspace_id
    delivery = x_github_delivery or f"{repo}#{number}@{pr.get('merged_at')}"
    if await _already_seen(ws, delivery):
        return _ignored("duplicate delivery", code=200)

    base = (pr.get("base") or {}).get("ref", "")
    default_branch = (event.get("repository") or {}).get("default_branch") or "main"
    trust = {"kind": "merged_pr", "scope": scope} if base == default_branch else None

    files = await fetch_pr_files(repo, number)
    meta = {
        "delivery_id": delivery, "repo": repo, "scope": scope, "pr_number": number,
        "pr_url": pr.get("html_url"), "merged_at": pr.get("merged_at"),
        "author": (pr.get("user") or {}).get("login"),
        "source_ref": f"github:{repo}#{number}",
        "meeting_date": (pr.get("merged_at") or "")[:10] or None,
        "base_branch": base, "reviewed_merge": trust is not None,
    }
    try:
        out = await ingest.submit_ingest(caller, "git_pr", render_pr(repo, scope, pr, files), meta,
                                         wait=WAIT_FOR_PROCESSING, trust=trust)
    except LLMUnavailable:
        # 503 makes GitHub mark the delivery failed so it can be redelivered once Claude is configured.
        raise HTTPException(status_code=503, detail="LLM not configured: set ANTHROPIC_API_KEY") from None
    return JSONResponse({"status": out["status"], "job_id": out["job_id"], "source_ref": meta["source_ref"]},
                        status_code=202)
