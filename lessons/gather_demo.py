"""A tiny experiment: sequential await vs asyncio.gather.

Run:  uv run python -m lessons.gather_demo
Each "tool" waits 1 second (like a slow database or web request).
"""

import asyncio
import time


async def slow_tool(name: str) -> str:
    await asyncio.sleep(1)  # while this waits, other tasks may run
    return f"result of {name}"


async def one_by_one() -> list[str]:
    results = []
    for name in ["A", "B", "C"]:
        results.append(await slow_tool(name))
    return results


async def all_at_once() -> list[str]:
    # slow_tool("A") does NOT run yet: it only creates a coroutine ("a promise").
    # gather starts them all and waits until every one is finished.
    coroutines = [slow_tool(name) for name in ["A", "B", "C"]]
    return await asyncio.gather(*coroutines)  # * unpacks the list into separate arguments


async def main() -> None:
    for label, fn in [("one by one", one_by_one), ("gather", all_at_once)]:
        start = time.perf_counter()
        results = await fn()
        print(f"{label:11} {time.perf_counter() - start:.1f}s  {results}")


asyncio.run(main())
