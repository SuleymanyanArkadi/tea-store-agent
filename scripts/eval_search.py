"""Measure the search: for each question, is the right chunk among the results?

Run:  uv run python -m scripts.eval_search            (the raw customer question is the query)
      uv run python -m scripts.eval_search --rewrite  (a model turns the question into keywords,
                                                       like the agent does when it calls the tool)
hit@1  = the right chunk is first;  hit@4 = it is among the 4 returned chunks;
MRR    = mean of 1/rank (1.0 = always first).
Questions of kind "none" have no right answer: we only show what search returned.
"""

import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

from anthropic import AsyncAnthropic

from app.config import settings
from app.db import SessionLocal
from app.knowledge import search

QUESTIONS = Path(__file__).parent.parent / "evals" / "search_questions.json"


REWRITE_PROMPT = (
    "Turn the customer's question into 3 to 6 English search keywords for the knowledge base "
    "of an online tea shop (topics: delivery, returns and refunds, payment, brewing, storage, "
    "caffeine, allergens, FAQ). Add likely synonyms. Answer with the words only, separated by "
    "spaces."
)


async def rewrite(client: AsyncAnthropic, question: str) -> str:
    response = await client.messages.create(
        model=settings.model,
        max_tokens=60,
        system=REWRITE_PROMPT,
        messages=[{"role": "user", "content": question}],
    )
    return response.content[0].text.strip()


def rank_of(expected: list[str], results: list[dict]) -> int | None:
    """1-based position of the first expected chunk in results, or None."""
    for position, chunk in enumerate(results, start=1):
        if f"{chunk['source']}|{chunk['title']}" in expected:
            return position
    return None


async def main() -> None:
    questions = json.loads(QUESTIONS.read_text())
    use_rewrite = "--rewrite" in sys.argv
    if use_rewrite:
        client = AsyncAnthropic(api_key=settings.anthropic_api_key)
        queries = await asyncio.gather(*(rewrite(client, item["q"]) for item in questions))
    else:
        queries = [item["q"] for item in questions]
    stats = defaultdict(lambda: {"n": 0, "hit1": 0, "hit4": 0, "rr": 0.0})
    async with SessionLocal() as session:
        for item, query in zip(questions, queries, strict=True):
            results = await search(session, query)
            titles = [f"{c['source']}|{c['title']}" for c in results]
            if item["kind"] == "none":
                print(f"[none] {item['q']}\n        query: {query}\n        returned: {titles}")
                continue
            rank = rank_of(item["expect"], results)
            s = stats[item["kind"]]
            s["n"] += 1
            s["hit1"] += rank == 1
            s["hit4"] += rank is not None
            s["rr"] += 1 / rank if rank else 0
            if rank != 1:
                print(f"[{item['kind']}] rank={rank}  {item['q']}")
                if use_rewrite:
                    print(f"        query: {query}")
                print(f"        expected: {item['expect']}\n        returned: {titles}")

    print("\nkind        n  hit@1  hit@4   MRR")
    total = {"n": 0, "hit1": 0, "hit4": 0, "rr": 0.0}
    for kind, s in stats.items():
        print(f"{kind:<10} {s['n']:>2}  {s['hit1']:>5}  {s['hit4']:>5}  {s['rr'] / s['n']:.2f}")
        for key in total:
            total[key] += s[key]
    n = total["n"]
    print(f"{'ALL':<10} {n:>2}  {total['hit1']:>5}  {total['hit4']:>5}  {total['rr'] / n:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
