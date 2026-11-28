"""Benchmark embedding models on MetaMob's own seed data (no database needed).

Usage:
  .venv/bin/python scripts/benchmark_embeddings.py [--models bge-m3 qwen3-embedding:0.6b] [--url http://localhost:11434/api/embed]

Three tests, every model embedding the same 91 seed chunks ("title\\ncontent", as the seed does):
  1. Retrieval: 22 natural questions worded unlike the note titles, each labelled with the note(s)
     that answer it. Recall@1, Recall@5, MRR over all 91 chunks.
  2. Update detection: new facts (e.g. "Blitz moved to Saturday", the PriceService PR) vs the note
     each one should supersede. Within the same scope/domain (what the conflict shortlist searches),
     is the right note ranked 1st, and by what margin over the most similar WRONG note?
  3. Speed: seconds to embed all 91 chunks.
Qwen3-Embedding's model card asks for an instruction prefix on queries, so it is also run with one.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from seed.seed_metamob import build_chunks  # noqa: E402

QWEN_INSTRUCTION = "Instruct: Given a question, retrieve company notes that answer it\nQuery: "

# question -> substrings of the chunk title(s) that answer it
QUERIES: list[tuple[str, list[str]]] = [
    ("How do purchases get validated on the server?", ["Server-authoritative purchases"]),
    ("How do we avoid granting an item twice when a receipt is retried?", ["Idempotency keys"]),
    ("Where are product ids defined in Lava Lagoon?", ["ProductCatalog module"]),
    ("What typing rules do our Lua scripts have to follow?", ["Luau strict mode"]),
    ("How should I save player data without losing it?", ["DataStore retries with UpdateAsync"]),
    ("Who has to approve my pull request?", ["Pull request review rules"]),
    ("When is the next weekend sale in Game A?", ["Live-Event Calendar — Weekend Shop Blitz"]),
    ("What's the Christmas event in Lava Lagoon?", ["Winter Lava Festival"]),
    ("Which bugs could I pick up in Game A?", ["Open Tasks — Bugs"]),
    ("What are the texture size limits for Game A models?", ["Brand, Art Guidelines and Asset Specs — Asset specs"]),
    ("Which colours do we use in Sky Pet Rescue?", ["Sky Pet Rescue — Asset Specs — Palette"]),
    ("What's the holiday event for the pet game?", ["Frosty Paws Holiday Event"]),
    ("How does the pet system work in the code?", ["Code Notes — Pet system"]),
    ("Which game are we trying to buy?", ["Turbo Kart Legends — Summary", "Acquisition discussion"]),
    ("How long until we run out of money?", ["Fundraising Update — November 2026 — Runway"]),
    ("What do senior engineers get paid?", ["Salary Bands 2026 — Engineering"]),
    ("Why was the starter pack made cheaper?", ["Decision: lower the starter pack price", "Pricing Review (2026-11-12) — Findings"]),
    ("What did the starter pack cost at launch?", ["Launch Pricing Meeting (2026-06-03) — Starter pack pricing decision"]),
    ("How often should our games run live events?", ["Growth Playbook — Live events cadence"]),
    ("What is the company's mission?", ["Company Overview — Mission"]),
    ("How did Game A make money in October?", ["Lava Lagoon Tycoon — Revenue Commentary — October 2026"]),
    ("What is planned for Sky Pet Rescue next quarter?", ["Roadmap — Q1 2027 (draft)"]),
]

_note = (ROOT / "seed/demo/2026-11-28_game_a_liveops_sync.md").read_text()
_blitz = next(p for p in _note.split("\n\n") if "Weekend Shop Blitz schedule change" in p)

# new fact -> (scope, domain, title substring of the note it should supersede)
UPDATES: list[tuple[str, str, str, str]] = [
    (_blitz, "game_a", "live_ops", "Live-Event Calendar — Weekend Shop Blitz"),
    ("PriceService is the single source of truth for Game A shop prices (PR #142). Prices no longer live in "
     "ReplicatedStorage/Config/Prices; ServerStorage/Services/PriceService.lua loads each developer product's "
     "Robux price with MarketplaceService:GetProductInfo at server start and the client calls GetDisplayPrices. "
     "Change prices only in the Creator Dashboard.", "game_a", "code", "Shop Code Architecture — Price config"),
    ("Winter Lava Festival moves to start on 2026-12-20 because of Roblox's platform holiday update. The snowflake "
     "quest UI deadline moves with it.", "game_a", "live_ops", "Winter Lava Festival"),
    ("Cloud Carnival in Sky Pet Rescue is extended from two days to three, with an extra sky-island pet drop on "
     "the final day.", "game_b", "live_ops", "Cloud Carnival"),
    ("DataStore writes in Lava Lagoon now go through the new ProfileStore wrapper. Do not call UpdateAsync "
     "directly; the wrapper handles retries, session locking and backoff.", "game_a", "code",
     "DataStore retries with UpdateAsync"),
    ("Decision: Game B starter pack price goes back up to 349 Robux from January after the December test showed "
     "299 attracted low-retention buyers.", "game_b", "monetisation", "Decision: lower the starter pack price"),
]


def cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) or 1) * (math.sqrt(sum(y * y for y in b)) or 1))


def embed(url: str, model: str, texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    with httpx.Client(timeout=300) as client:
        for i in range(0, len(texts), 16):
            r = client.post(url, json={"model": model, "input": texts[i:i + 16]})
            r.raise_for_status()
            out += r.json()["embeddings"]
    return out


def run(url: str, model: str, query_prefix: str, chunks: list[dict], doc_vecs: list[list[float]]) -> dict:
    titles = [c["title"] for c in chunks]
    # 1. retrieval
    qv = embed(url, model, [query_prefix + q for q, _ in QUERIES])
    r1 = r5 = mrr = 0.0
    misses = []
    for (q, want), v in zip(QUERIES, qv):
        ranked = sorted(range(len(chunks)), key=lambda i: cos(v, doc_vecs[i]), reverse=True)
        rank = next(n for n, i in enumerate(ranked, 1) if any(w in titles[i] for w in want))
        r1 += rank == 1
        r5 += rank <= 5
        mrr += 1 / rank
        if rank > 1:
            misses.append(f"#{rank} for {q!r} (top: {titles[ranked[0]][:55]})")
    n = len(QUERIES)
    # 2. update detection (documents vs documents: no query prefix)
    uv = embed(url, model, [u[0] for u in UPDATES])
    upd = []
    for (text, scope, domain, target), v in zip(UPDATES, uv):
        same = [i for i, c in enumerate(chunks) if c["scope"] == scope and c["domain"] == domain]
        sims = sorted(((cos(v, doc_vecs[i]), titles[i]) for i in same), reverse=True)
        pos = next(s for s, t in sims if target in t)
        best_wrong = max(s for s, t in sims if target not in t)
        rank = next(k for k, (_, t) in enumerate(sims, 1) if target in t)
        upd.append((target, rank, pos, best_wrong))
    return {"r1": r1 / n, "r5": r5 / n, "mrr": mrr / n, "misses": misses, "upd": upd}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["bge-m3", "qwen3-embedding:0.6b"])
    ap.add_argument("--url", default="http://localhost:11434/api/embed")
    args = ap.parse_args()
    chunks = build_chunks()
    docs = [f"{c['title']}\n{c['content']}" for c in chunks]
    runs = []
    for model in args.models:
        t = time.time()
        dv = embed(args.url, model, docs)
        secs = time.time() - t
        variants = [("", "no prefix")]
        if "qwen3" in model:
            variants.append((QWEN_INSTRUCTION, "query instruction"))
        for prefix, label in variants:
            res = run(args.url, model, prefix, chunks, dv)
            res.update(model=model, variant=label, secs=secs, dims=len(dv[0]))
            runs.append(res)

    print(f"\n{len(chunks)} chunks, {len(QUERIES)} questions, {len(UPDATES)} update pairs\n")
    print(f"{'model':38} {'R@1':>5} {'R@5':>5} {'MRR':>5} {'upd top-1':>9} {'upd min margin':>14} {'embed 91':>8}")
    for r in runs:
        top1 = sum(u[1] == 1 for u in r["upd"])
        margin = min(u[2] - u[3] for u in r["upd"])
        print(f"{r['model'] + ' (' + r['variant'] + ')':38} {r['r1']:5.2f} {r['r5']:5.2f} {r['mrr']:5.2f} "
              f"{top1:>5}/{len(UPDATES)} {margin:>+14.3f} {r['secs']:>7.1f}s")
    for r in runs:
        print(f"\n--- {r['model']} ({r['variant']}) ---")
        print("  update pairs: rank | sim to right note | best wrong note | margin")
        for target, rank, pos, wrong in r["upd"]:
            print(f"    #{rank}  {pos:.3f}  {wrong:.3f}  {pos - wrong:+.3f}  {target}")
        if r["misses"]:
            print("  retrieval misses (rank of first correct note):")
            for m in r["misses"]:
                print("    " + m)


if __name__ == "__main__":
    main()
