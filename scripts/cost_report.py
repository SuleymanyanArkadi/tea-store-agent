"""What the agent costs, from the llm_calls table.

Run:  uv run python -m scripts.cost_report [days]      (default: 7)

One customer message is one "request" (1-6 model calls). The report shows the cost per
request, how much of the input came from the cache, and the slowest requests.
"""

import asyncio
import sys

from sqlalchemy import text

from app.db import SessionLocal, engine

TOTALS = """
select model,
       count(distinct request_id) as requests,
       count(*) as calls,
       sum(input_tokens) as inp, sum(output_tokens) as outp,
       sum(cache_write_tokens) as cw, sum(cache_read_tokens) as cr,
       sum(cost_usd) as cost, count(*) filter (where cost_usd is null) as unpriced
from llm_calls where created_at > now() - make_interval(days => :days)
group by model order by model
"""

PER_REQUEST = """
select percentile_cont(0.5) within group (order by c) as median,
       percentile_cont(0.95) within group (order by c) as p95,
       max(c) as worst,
       percentile_cont(0.5) within group (order by l) as median_ms,
       percentile_cont(0.95) within group (order by l) as p95_ms
from (select sum(cost_usd) as c, sum(latency_ms) as l from llm_calls
      where created_at > now() - make_interval(days => :days) group by request_id) t
"""

DAILY = """
select created_at::date as day, count(distinct request_id) as requests, sum(cost_usd) as cost
from llm_calls where created_at > now() - make_interval(days => :days)
group by 1 order by 1
"""


async def main() -> None:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    async with SessionLocal() as session:
        totals = (await session.execute(text(TOTALS), {"days": days})).mappings().all()
        per_request = (await session.execute(text(PER_REQUEST), {"days": days})).mappings().one()
        daily = (await session.execute(text(DAILY), {"days": days})).mappings().all()
    await engine.dispose()

    if not totals:
        print(f"no model calls in the last {days} days")
        return
    print(f"last {days} days")
    for t in totals:
        prompt = t["inp"] + t["cw"] + t["cr"]
        hit = t["cr"] / prompt if prompt else 0
        cost = t["cost"] or 0
        print(
            f"{t['model']}: {t['requests']} requests, {t['calls']} model calls, "
            f"${cost:.4f} total, ${cost / t['requests']:.5f} per request"
        )
        print(
            f"  tokens: input {t['inp']}, cache written {t['cw']}, cache read {t['cr']}, "
            f"output {t['outp']}; {hit:.0%} of the prompt came from the cache"
        )
        if t["unpriced"]:
            print(f"  WARNING: {t['unpriced']} calls have no price (model not in app/usage.py)")
    print(
        f"per request: median ${per_request['median'] or 0:.5f}, p95 ${per_request['p95'] or 0:.5f}, "
        f"worst ${per_request['worst'] or 0:.5f}"
    )
    print(
        f"answer time (model only): median {per_request['median_ms']:.0f} ms, "
        f"p95 {per_request['p95_ms']:.0f} ms"
    )
    print("by day:")
    for d in daily:
        print(f"  {d['day']}  {d['requests']:>4} requests  ${d['cost'] or 0:.4f}")


if __name__ == "__main__":
    asyncio.run(main())
