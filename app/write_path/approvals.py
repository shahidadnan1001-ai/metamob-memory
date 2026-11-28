"""Approval queue transitions (LLD section 6 step 4, HLD section 5).

Approver rule:
- the reviewer must be a human (agents can never approve);
- domain in FOUNDER_APPROVAL_DOMAINS -> role 'executive' only;
- otherwise role 'executive' or 'core_team';
- and in every case the reviewer's grants must allow the item's scope + domain
  (the commit then runs under the reviewer's own grants, so RLS double-checks).
Contractors and agents can never approve.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from app.auth.policy import Caller
from app.config import settings
from app.db.session import plain_connection, rls_transaction
from app.vocab import DOMAINS, FOUNDER_APPROVAL_DOMAINS, SCOPES
from app.write_path import worker
from app.write_path.commit import ApprovalStateError, commit_item

REVIEWER_ROLES = ("executive", "core_team")
_STATUSES = ("pending", "approved", "rejected")


def is_uuid(v: Any) -> bool:
    try:
        uuid.UUID(str(v))
        return True
    except (ValueError, TypeError):
        return False


def can_review(caller: Caller, scope: str, domain: str) -> bool:
    if caller.principal.principal_type != "human":
        return False
    role = caller.grants.role
    if domain in FOUNDER_APPROVAL_DOMAINS:
        if role != "executive":
            return False
    elif role not in REVIEWER_ROLES:
        return False
    return caller.grants.allows(scope, domain)


def _row_to_dict(r: Any) -> dict:
    d = dict(r)
    for k in ("id", "proposed_by", "reviewed_by"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    if isinstance(d.get("payload"), str):
        d["payload"] = json.loads(d["payload"])
    if d.get("created_at") is not None:
        d["created_at"] = d["created_at"].isoformat()
    return d


async def list_reviewable(caller: Caller, status: str = "pending", limit: int = 200) -> list[dict]:
    """Approval rows the caller may review (approver rule + grants), newest first."""
    if status not in _STATUSES:
        raise ValueError(f"status must be one of {_STATUSES}")
    if caller.principal.principal_type != "human" or caller.grants.role not in REVIEWER_ROLES:
        return []
    async with plain_connection() as conn:
        rows = await conn.fetch(
            """SELECT a.*, p.display_name AS proposed_by_name
                 FROM approval_queue a LEFT JOIN principals p ON p.id = a.proposed_by
                WHERE a.workspace_id = $1 AND a.status = $2
                ORDER BY a.created_at DESC LIMIT $3""",
            caller.grants.workspace_id, status, limit)
    return [_row_to_dict(r) for r in rows if can_review(caller, r["scope"], r["domain"])]


async def _fetch_approval(workspace_id: str, approval_id: str):
    if not is_uuid(approval_id):
        return None
    async with plain_connection() as conn:
        return await conn.fetchrow(
            "SELECT * FROM approval_queue WHERE id = $1::uuid AND workspace_id = $2",
            str(approval_id), workspace_id)


async def decide(caller: Caller, approval_id: str, action: str, comment: str = "") -> dict:
    if action not in ("approve", "reject"):
        raise ValueError("action must be 'approve' or 'reject'")
    ws = caller.grants.workspace_id
    row = await _fetch_approval(ws, approval_id)
    if row is None:
        raise LookupError("approval not found")
    if not can_review(caller, row["scope"], row["domain"]):
        async with plain_connection() as conn:
            await conn.execute(
                """INSERT INTO audit_log (workspace_id, principal_id, action, query_text, returned_ids, policy_reason)
                   VALUES ($1, $2::uuid, 'write_review_denied', $3, ARRAY[$4::uuid], $5)""",
                ws, caller.principal.id, action, row["id"],
                f"role={caller.grants.role} type={caller.principal.principal_type} "
                f"cannot review {row['scope']}/{row['domain']}")
        raise PermissionError("you are not an approver for this item's scope/domain")
    if row["status"] != "pending":
        raise ApprovalStateError(f"approval already {row['status']}")

    if action == "reject":
        async with plain_connection() as conn:
            async with conn.transaction():
                updated = await conn.fetchval(
                    """UPDATE approval_queue SET status = 'rejected', reviewed_by = $2::uuid
                        WHERE id = $1 AND status = 'pending' RETURNING id""", row["id"], caller.principal.id)
                if updated is None:
                    raise ApprovalStateError("approval already decided")
                await conn.execute(
                    """INSERT INTO audit_log (workspace_id, principal_id, action, query_text, returned_ids, policy_reason)
                       VALUES ($1, $2::uuid, 'write_rejected', $3, ARRAY[$4::uuid], $5)""",
                    ws, caller.principal.id, comment[:1000] or None, row["id"],
                    f"rejected {row['target_table']} {row['scope']}/{row['domain']}")
        return {"status": "rejected", "approval_id": str(row["id"])}

    committed = await commit_item(ws, row, caller.grants, auto=False, comment=comment)
    return {"status": "approved", "approval_id": str(row["id"]), "committed_id": committed["committed_id"],
            "superseded_id": committed["superseded_id"]}


async def _validate_explicit_supersede(caller: Caller, table: str, scope: str, domain: str, sid: str) -> str:
    """A human correction may name the row it replaces; it must be active, visible to the
    caller under RLS, and in the same scope/domain."""
    if table not in worker.TARGET_TABLES or not is_uuid(sid):
        raise ValueError("supersedes_id is not a valid id")
    async with rls_transaction(caller.grants) as conn:
        ok = await conn.fetchval(  # table name comes from a fixed whitelist, never user text
            f"SELECT id FROM {table} WHERE id = $1::uuid AND scope = $2 AND domain = $3 AND status = 'active'",
            sid, scope, domain)
    if ok is None:
        raise ValueError("supersedes_id is not an active row in this scope/domain")
    return str(ok)


async def propose_update(caller: Caller, target_table: str, scope: str, domain: str, payload: dict,
                         *, risk_level: str | None = None) -> dict:
    if target_table not in worker.TARGET_TABLES:
        raise ValueError(f"target_table must be one of {worker.TARGET_TABLES}")
    if scope not in SCOPES or domain not in DOMAINS:
        raise ValueError("unknown scope or domain")
    if risk_level not in (None, "low", "high"):
        raise ValueError("risk_level must be 'low' or 'high'")
    if not caller.grants.allows(scope, domain):
        raise PermissionError(f"your grants do not allow proposing into {scope}/{domain}")
    payload = dict(payload or {})
    raw = {k: payload.get(k, "") for k in worker.ITEM_FIELDS}
    raw.update({"target_table": target_table, "scope": scope, "domain": domain})
    for extra in ("quarter", "game_id", "target_value", "current_value"):
        if extra in payload:
            raw[extra] = payload[extra]
    item = worker.normalise_item(raw)
    if not (item["content"] or item["decision"]).strip():
        raise ValueError("payload needs content (or decision)")

    explicit = None
    if payload.get("supersedes_id"):
        explicit = await _validate_explicit_supersede(caller, target_table, scope, domain, str(payload["supersedes_id"]))
    via = "agent_proposal" if caller.principal.principal_type != "human" else "human_proposal"
    source_ref = str(payload.get("source_ref") or f"{via}:{caller.principal.id}")
    res = await worker.route_item(caller, item, source_ref=source_ref, via=via, min_risk=risk_level,
                                  judge_failure="ignore", explicit_supersedes=explicit)
    out = {"approval_id": res["approval_id"], "status": res["status"], "risk_level": res["risk_level"],
           "supersedes_id": res.get("supersedes_id")}
    if res.get("committed_id"):
        out["committed_id"] = res["committed_id"]
    if res.get("duplicate_of"):
        out["duplicate_of"] = res["duplicate_of"]
    return out


async def memory_version(workspace_id: str | None = None) -> int:
    """max(outbox_events.id) for the workspace, or 0. The read path uses it in cache keys."""
    async with plain_connection() as conn:
        v = await conn.fetchval("SELECT max(id) FROM outbox_events WHERE workspace_id = $1",
                                workspace_id or settings.workspace_id)
    return int(v or 0)
