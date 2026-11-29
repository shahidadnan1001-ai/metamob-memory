"""Step 5: atomic commit (LLD section 6, HLD 3.2 step 4).

ONE transaction under `rls_transaction(committer_grants)`:
  insert new active row -> mark superseded row -> approval_queue approved ->
  outbox_events memory.committed (+ memory.superseded) -> audit_log write_approved.
The committer's grants are applied with SET LOCAL, so for human approvals RLS re-checks the
reviewer's own scope/domain on the INSERT/UPDATE (defence in depth). Auto-approvals use
system_grants(workspace_id). approval_queue / outbox_events / audit_log are not RLS tables but
are written on the SAME connection so everything commits or rolls back together.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app import embeddings
from app.auth.policy import SYSTEM_PRINCIPAL_ID, EffectiveGrants
from app.db.session import rls_transaction, to_pgvector


class ApprovalStateError(ValueError):
    """The approval row is no longer pending (already decided)."""


def _payload(row: Any) -> dict:
    p = row["payload"]
    return json.loads(p) if isinstance(p, str) else dict(p or {})


def parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def quarter_of(dt: datetime) -> str:
    return f"{dt.year}-Q{(dt.month - 1) // 3 + 1}"


def _num(v: Any):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def _text_for_embedding(p: dict) -> str:
    return "\n".join(x for x in (p.get("title", ""), p.get("content", "")) if x)


async def commit_item(workspace_id: str, approval_row: Any, committer_grants: EffectiveGrants, *,
                      auto: bool = False, comment: str = "") -> dict:
    """Commit one approval_queue row. Returns {committed_id, superseded_id, table, event_ids}."""
    p = _payload(approval_row)
    approval_id = str(approval_row["id"])
    table = approval_row["target_table"]
    scope, domain = approval_row["scope"], approval_row["domain"]
    title = p.get("title") or (p.get("content") or "")[:80] or "Untitled"
    wanted_sup = p.get("supersedes_id") or None
    is_system = committer_grants.principal_id == SYSTEM_PRINCIPAL_ID
    reviewer_id = None if (auto or is_system) else committer_grants.principal_id
    vec = await embeddings.embed_one(_text_for_embedding(p)) if table == "document_chunks" else None

    async with rls_transaction(committer_grants) as conn:
        locked = await conn.fetchrow(
            "SELECT status FROM approval_queue WHERE id = $1::uuid AND workspace_id = $2 FOR UPDATE",
            approval_id, workspace_id)
        if locked is None:
            raise LookupError("approval not found")
        if locked["status"] != "pending":
            raise ApprovalStateError(f"approval already {locked['status']}")

        superseded_id: str | None = None
        superseded_title: str | None = None  # the OLD row's own title, for the memory.superseded event
        if table == "document_chunks":
            old = None
            if wanted_sup:
                old = await conn.fetchrow(
                    """SELECT id, doc_id, version, status FROM document_chunks
                        WHERE id = $1::uuid AND workspace_id = $2 AND scope = $3 AND domain = $4 FOR UPDATE""",
                    wanted_sup, workspace_id, scope, domain)
                if old is not None and old["status"] != "active":
                    # superseded meanwhile: chain onto the current head of the same document
                    old = await conn.fetchrow(
                        """SELECT id, doc_id, version, status FROM document_chunks
                            WHERE doc_id = $1 AND workspace_id = $2 AND scope = $3 AND domain = $4
                              AND status = 'active' ORDER BY version DESC LIMIT 1 FOR UPDATE""",
                        old["doc_id"], workspace_id, scope, domain)
            new_id = await conn.fetchval(
                """INSERT INTO document_chunks (workspace_id, doc_id, title, content, embedding, scope, domain,
                                                status, supersedes_id, version, source_ref)
                   VALUES ($1, COALESCE($2::uuid, gen_random_uuid()), $3, $4, $5::vector, $6, $7,
                           'active', $8::uuid, $9, $10)
                   RETURNING id""",
                workspace_id, str(old["doc_id"]) if old else None, title, p.get("content") or title,
                to_pgvector(vec), scope, domain, str(old["id"]) if old else None,
                (old["version"] + 1) if old else 1, p.get("source_ref"))
            if old:
                superseded_id = str(old["id"])
                superseded_title = await conn.fetchval(
                    "UPDATE document_chunks SET status = 'superseded', updated_at = now() WHERE id = $1 RETURNING title",
                    old["id"])
        elif table == "decisions":
            old = None
            if wanted_sup:
                old = await conn.fetchrow(
                    """SELECT id FROM decisions WHERE id = $1::uuid AND workspace_id = $2 AND scope = $3
                          AND domain = $4 AND status = 'active' FOR UPDATE""",
                    wanted_sup, workspace_id, scope, domain)
            decided_at = parse_ts(p.get("decided_at")) or datetime.now(timezone.utc)
            new_id = await conn.fetchval(
                """INSERT INTO decisions (workspace_id, title, decision, rationale, decided_by, decided_at,
                                          scope, domain, status, supersedes_id, source_ref)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'active', $9::uuid, $10) RETURNING id""",
                workspace_id, title, p.get("decision") or p.get("content") or title, p.get("rationale") or "",
                p.get("decided_by") or "unknown", decided_at, scope, domain,
                str(old["id"]) if old else None, p.get("source_ref"))
            if old:
                superseded_id = str(old["id"])
                superseded_title = await conn.fetchval(
                    "UPDATE decisions SET status = 'superseded' WHERE id = $1 RETURNING title", old["id"])
        elif table == "goals":
            old = None
            if wanted_sup:
                old = await conn.fetchrow(
                    """SELECT id FROM goals WHERE id = $1::uuid AND workspace_id = $2 AND scope = $3
                          AND domain = $4 AND status = 'active' FOR UPDATE""",
                    wanted_sup, workspace_id, scope, domain)
            ref_dt = (parse_ts(p.get("decided_at")) or parse_ts(p.get("meeting_date"))
                      or datetime.now(timezone.utc))
            quarter = str(p.get("quarter") or quarter_of(ref_dt))
            game_id = p.get("game_id") or (scope if scope.startswith("game_") else None)
            new_id = await conn.fetchval(
                """INSERT INTO goals (workspace_id, quarter, game_id, target_desc, target_value, current_value,
                                      scope, domain, status)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'active') RETURNING id""",
                workspace_id, quarter, game_id, p.get("content") or title, _num(p.get("target_value")),
                _num(p.get("current_value")), scope, domain)
            if old:
                superseded_id = str(old["id"])
                superseded_title = await conn.fetchval(
                    "UPDATE goals SET status = 'superseded' WHERE id = $1 RETURNING target_desc", old["id"])
        else:
            raise ValueError(f"unsupported target_table {table!r}")

        await conn.execute(
            "UPDATE approval_queue SET status = 'approved', reviewed_by = $2::uuid WHERE id = $1::uuid",
            approval_id, reviewer_id)
        base = {"table": table, "scope": scope, "domain": domain, "title": title, "approval_id": approval_id}
        event_ids = [await conn.fetchval(
            "INSERT INTO outbox_events (workspace_id, event_type, payload) VALUES ($1, 'memory.committed', $2::jsonb) RETURNING id",
            workspace_id, json.dumps({**base, "id": str(new_id), "supersedes_id": superseded_id}))]
        if superseded_id:
            event_ids.append(await conn.fetchval(
                "INSERT INTO outbox_events (workspace_id, event_type, payload) VALUES ($1, 'memory.superseded', $2::jsonb) RETURNING id",
                workspace_id, json.dumps({**base, "id": superseded_id, "title": superseded_title or title,
                                          "superseded_by": str(new_id), "superseded_by_title": title})))
        actor = committer_grants.principal_id
        await conn.execute(
            """INSERT INTO audit_log (workspace_id, principal_id, action, query_text, returned_ids, policy_reason)
               VALUES ($1, $2::uuid, $3, $4, $5::uuid[], $6)""",
            workspace_id, actor, "write_auto_approved" if auto else "write_approved", title[:500],
            [str(new_id)] + ([superseded_id] if superseded_id else []),
            (f"auto-approved low-risk {table} {scope}/{domain}" if auto
             else f"approved {table} {scope}/{domain} approval={approval_id}")
            + (f"; comment: {comment[:500]}" if comment else ""))

    return {"committed_id": str(new_id), "superseded_id": superseded_id, "table": table,
            "event_ids": [int(e) for e in event_ids]}
