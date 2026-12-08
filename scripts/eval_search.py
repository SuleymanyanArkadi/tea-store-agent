"""Measure the search: for each question, is the right chunk among the results?

Run:  uv run python -m scripts.eval_search
hit@1  = the right chunk is first;  hit@4 = it is among the 4 returned chunks;
MRR    = mean of 1/rank (1.0 = always first).
Questions of kind "none" have no right answer: we only show what search returned.
"""

import asyncio
import json
from collections import defaultdict
from pathlib import Path

from app.db import SessionLocal
from app.knowledge import search

QUESTIONS = Path(__file__).parent.parent / "evals" / "search_questions.json"


def rank_of(expected: list[str], results: list[dict]) -> int | None:
    """1-based position of the first expected chunk in results, or None."""
    for position, chunk in enumerate(results, start=1):
        if f"{chunk['source']}|{chunk['title']}" in expected:
            return position
    return None


async def main() -> None:
    questions = json.loads(QUESTIONS.read_text())
    stats = defaultdict(lambda: {"n": 0, "hit1": 0, "hit4": 0, "rr": 0.0})
    async with SessionLocal() as session:
        for item in questions:
            results = await search(session, item["q"])
            titles = [f"{c['source']}|{c['title']}" for c in results]
            if item["kind"] == "none":
                print(f"[none] {item['q']}\n        returned: {titles}")
                continue
            rank = rank_of(item["expect"], results)
            s = stats[item["kind"]]
            s["n"] += 1
            s["hit1"] += rank == 1
            s["hit4"] += rank is not None
            s["rr"] += 1 / rank if rank else 0
            if rank != 1:
                print(f"[{item['kind']}] rank={rank}  {item['q']}")
                print(f"        expected: {item['expect']}\n        returned: {titles}")

    print("\nkind        n  hit@1  hit@4   MRR")
    total = {"n": 0, "hit1": 0, "hit4": 0, "rr": 0.0}
    for kind, s in stats.items():
        print(f"{kind:<10} {s['n']:>2}  {s['hit1']:>5}  {s['hit4']:>5}  {s['rr'] / s['n']:.2f}")
        for key in total:
            total[key] += s[key]
    n = total["n"]
    print(f"{'ALL':<10} {n:>2}  {total['hit1']:>5}  {total['hit4']:>5}  {total['rr'] / n:.2f}")


asyncio.run(main())
