"""Read path orchestration: classify -> gate -> RLS retrieve -> grounded generate -> audit.

A fully refused intent is declined with ZERO memory-table queries (only an audit_log row).
"""
from __future__ import annotations

import copy

from app.auth.policy import Caller
from app.db.session import plain_connection
from app.read_path import generator, retriever, router
from app.vocab import SCOPES

_METRIC_DOMAINS = {"metrics", "finance"}


async def _audit(caller: Caller, action: str, query: str, returned_ids: list[str], reason: str) -> int:
    g = caller.grants
    async with plain_connection() as conn:
        return int(await conn.fetchval(
            """INSERT INTO audit_log (workspace_id, principal_id, action, query_text, returned_ids, policy_reason)
               VALUES ($1, $2::uuid, $3, $4, $5::uuid[], $6) RETURNING id""",
            g.workspace_id, g.principal_id, action, query, returned_ids, reason))


def _dedupe(ids: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for i in ids:
        seen.setdefault(str(i), None)
    return list(seen)


async def answer_query(caller: Caller, query: str, *, scope_hint: str | None = None) -> dict:
    grants = caller.grants
    query = (query or "").strip()
    hint = scope_hint if scope_hint in SCOPES else None

    version = await generator.memory_version(grants.workspace_id)
    key = generator.cache_key(grants, query, version, hint or "")
    cached = generator.cache_get(key)
    if cached is not None:
        result = copy.deepcopy(cached["result"])
        result["audit_id"] = await _audit(caller, cached["action"], query, cached["ids"], cached["reason"] + " (cached)")
        result["cached"] = True
        return result

    intent = await router.classify(query)
    if hint and not intent.scopes:
        intent = router.Intent(routes=intent.routes, scopes=(hint,), domains=intent.domains,
                               topic=intent.topic, quarter=intent.quarter)
    gr = router.gate(grants, intent)

    if gr.fully_refused:
        reason = "denied: " + "; ".join(gr.denied_labels)
        audit_id = await _audit(caller, "query_denied", query, [], reason)
        # The caller learns only THAT it was refused; which topics stays in the audit log (admins).
        result = {"answer": gr.refusal_text, "citations": [], "refused": True,
                  "route": "refused", "audit_id": audit_id, "cached": False}
        generator.cache_put(key, {"result": result, "action": "query_denied", "ids": [], "reason": reason})
        return result

    ai = gr.allowed_intent
    search_text = f"{query} {ai.topic}".strip() if ai.topic and ai.topic.lower() not in query.lower() else query
    chunks: list[dict] = []
    decisions: list[dict] = []
    goals: list[dict] = []
    metrics: list[dict] = []

    if "hybrid" in ai.routes:
        chunks = await retriever.search_chunks(grants, search_text, scopes=list(ai.scopes), domains=list(ai.domains))
    if "sql_metrics" in ai.routes:
        goals = await retriever.get_goals(grants, ai.quarter or None)
        metrics = await retriever.get_game_metrics(grants)
        scopes = set(ai.scopes)
        # Company-wide goals belong in any "this quarter's goals" answer. RLS already dropped
        # them for callers without the 'global' scope, so this adds nothing they can't see.
        goals = [g for g in goals if g.get("scope") in scopes | {"global"}]
        metrics = [m for m in metrics if m.get("scope") in scopes]
        wanted = _METRIC_DOMAINS & set(ai.domains)
        if wanted:
            metrics = [m for m in metrics if m.get("domain") in wanted]
    if "decisions" in ai.routes:
        dscope = ai.scopes[0] if len(ai.scopes) == 1 else None
        decisions = await retriever.get_decisions(grants, dscope, ai.topic or query, include_history=True)
        decisions = [d for d in decisions if d.get("scope") in set(ai.scopes)]

    # Partly refused: answer only the permitted part, with no refusal text and no flag in the
    # response. What was withheld is recorded in the audit log below (admins only).
    refusal_suffix = ""
    answer, citations = await generator.generate(query, chunks=chunks, decisions=decisions, goals=goals,
                                                 metrics=metrics, refusal_suffix=refusal_suffix)
    used = _dedupe([r["id"] for r in (*chunks, *decisions, *goals, *metrics)])
    reason = "allowed: scopes=" + ",".join(ai.scopes) + " domains=" + ",".join(ai.domains)
    if gr.denied_labels:
        reason += " | withheld: " + "; ".join(gr.denied_labels)
    audit_id = await _audit(caller, "query_allowed", query, used, reason)
    result = {"answer": answer, "citations": citations, "refused": False,
              "route": "+".join(ai.routes),
              "audit_id": audit_id, "cached": False}
    generator.cache_put(key, {"result": result, "action": "query_allowed", "ids": used, "reason": reason})
    return result
