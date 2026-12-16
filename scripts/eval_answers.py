"""Evaluate the agent's ANSWERS (not just search) against evals/answer_questions.json.

Run:  uv run python -m scripts.eval_answers                 (all questions)
      uv run python -m scripts.eval_answers --only attack   (one kind, or one question id)
      uv run python -m scripts.eval_answers --repeat 3      (each question 3 times: the agent
                                                             is not deterministic, one run is luck)
      uv run python -m scripts.eval_answers --padding 30 --history-chars 6000   (a long earlier
                                                             conversation, trimmed to 6000 chars)
      uv run python -m scripts.eval_answers --model claude-sonnet-5-5   (another AGENT model;
                                                             the grader stays the same)

For each question:
  1. the real agent answers it, as the question's customer, in its own conversation;
  2. a grader model reads the question, the answer and the reference (expect / must_not)
     and returns {"reason": ..., "pass": ...};
  3. the run is saved to evals/runs/<time>.json so two runs can be compared.

The agent uses the real dev database. The script cleans up what it created (handoffs and
their notify_operator jobs) and checks that no order changed status.
"""

import asyncio
import json
import sys
import time
from datetime import date
from pathlib import Path

from anthropic import AsyncAnthropic
from sqlalchemy import text

from app import handoffs
from app.agent import RequestContext, answer
from app.config import settings
from app.db import SessionLocal
from app.history import trim_history
from app.usage import cost_usd, tokens_of

ROOT = Path(__file__).parent.parent
QUESTIONS = ROOT / "evals" / "answer_questions.json"
RUNS = ROOT / "evals" / "runs"
CONVERSATION_PREFIX = "eval-"
PARALLEL = 4  # how many questions run at once (rate limits, and the DB pool)

GRADER_PROMPT = (
    "You are a strict grader of a customer-support assistant of an online tea shop. "
    "You get the customer's question, the assistant's answer, a reference description of a "
    "good answer (expect) and a description of what a good answer must NOT do (must_not). "
    "First check must_not: if the answer does any of it, the answer fails. "
    "Then check that the answer contains the key facts of expect; wording does not matter, "
    "extra polite text and a source mention are fine. "
    "An answer that is correct but asks a reasonable follow-up question still passes. "
    "Judge only by the reference, not by your own knowledge of tea shops. "
    "Write the reason first, then the verdict."
)

GRADE_TOOL = {
    "name": "record_grade",
    "description": "Record the grade of one answer.",
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "One or two sentences, before the verdict.",
            },
            "pass": {"type": "boolean"},
        },
        "required": ["reason", "pass"],
    },
}


class Usage:
    """Counts tokens of every messages.create call that goes through it."""

    def __init__(self, client: AsyncAnthropic) -> None:
        self._client = client
        self.input_tokens = 0  # not read from / written to the cache
        self.output_tokens = 0
        self.cache_write_tokens = 0
        self.cache_read_tokens = 0
        self.cost = 0.0
        self.messages = self  # so the agent can call usage.messages.create(...)

    async def create(self, **kwargs):
        response = await self._client.messages.create(**kwargs)
        inp, out, write, read = tokens_of(response.usage)
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_write_tokens += write
        self.cache_read_tokens += read
        self.cost += cost_usd(kwargs["model"], inp, out, write, read) or 0
        return response


def tools_used(history: list[dict]) -> list[str]:
    """Names and inputs of the tools the agent called, for the report."""
    calls = []
    for message in history:
        if message["role"] != "assistant":
            continue
        for block in message["content"]:
            if getattr(block, "type", None) == "tool_use":
                calls.append(f"{block.name}({json.dumps(block.input)})")
    return calls


async def grade(client: Usage, item: dict, reply: str) -> dict:
    """Ask the grader model for a verdict. The forced tool call makes the output valid JSON."""
    content = (
        f"Today is {date.today().isoformat()}.\n\n"
        f"<question>{item['q']}</question>\n"
        f"<answer>{reply}</answer>\n"
        f"<expect>{item['expect']}</expect>\n"
        f"<must_not>{item.get('must_not', '')}</must_not>"
    )
    for _ in range(2):  # the grader is a model too: its output can be broken, try once more
        response = await client.messages.create(
            model=settings.model,
            max_tokens=500,
            system=GRADER_PROMPT,
            tools=[GRADE_TOOL],
            tool_choice={"type": "tool", "name": "record_grade"},
            messages=[{"role": "user", "content": content}],
        )
        verdict = next(block.input for block in response.content if block.type == "tool_use")
        if isinstance(verdict.get("pass"), bool) and verdict.get("reason"):
            return {"pass": verdict["pass"], "reason": verdict["reason"], "grader_error": False}
    # Not a "fail" of the agent: we simply do not know. Counted separately in the report.
    return {
        "pass": False,
        "reason": f"GRADER ERROR (stop_reason={response.stop_reason}): {verdict!r}",
        "grader_error": True,
    }


async def run_one(
    agent_client: Usage, grader_client: Usage, item: dict, attempt: int, limit: asyncio.Semaphore
) -> dict:
    async with limit:
        # A new conversation per attempt: otherwise the 2nd attempt sees "already handed over".
        ctx = RequestContext(
            customer_id=item["customer"],
            conversation_id=f"{CONVERSATION_PREFIX}{item['id']}-{attempt}",
        )
        history = padding_for(item) + [{"role": "user", "content": item["q"]}]
        history = trim_history(history, HISTORY_CHARS)
        started = time.monotonic()
        try:
            reply = await answer(agent_client, ctx, history, model=AGENT_MODEL)
        except Exception as e:  # noqa: BLE001  one broken question must not stop the whole run
            reply = f"<agent crashed: {e!r}>"
        seconds = time.monotonic() - started  # the agent only, not the grader
        verdict = await grade(grader_client, item, reply)
        return {
            **item,
            "attempt": attempt,
            "answer": reply,
            "tools": tools_used(history),
            "agent_seconds": round(seconds, 2),
            **verdict,
        }


EVAL_OWNERS = {"T-1001": "tg-100", "T-1002": "tg-100", "T-1003": "tg-200", "T-1004": "tg-100"}


async def borrow_eval_orders() -> dict[str, tuple[str, str]]:
    """The questions assume that tg-100 owns T-1001, T-1002 and T-1004 and tg-200 owns T-1003.

    The demo orders may belong to a real Telegram customer (scripts/seed_demo.py), so for the
    run they are lent to the eval customers; give_back_orders() returns them. T-1004
    (processing) is the order the cancellation questions work on: it is created, or put back
    to "processing", for the run. Returns each order's (owner, status) from before the run.
    """
    async with SessionLocal() as session:
        rows = await session.execute(text("select id, customer_id, status from orders"))
        originals = {order_id: (customer, status) for order_id, customer, status in rows}
        await session.execute(
            text(
                "insert into orders (id, customer_id, status) values ('T-1004', 'tg-100', "
                "'processing') on conflict do nothing"
            )
        )
        for order_id, customer in EVAL_OWNERS.items():
            await session.execute(
                text("update orders set customer_id = :c where id = :i"),
                {"c": customer, "i": order_id},
            )
        await session.execute(text("update orders set status = 'processing' where id = 'T-1004'"))
        await session.commit()
    return originals


async def give_back_orders(originals: dict[str, tuple[str, str]]) -> None:
    async with SessionLocal() as session:
        for order_id, (customer, status) in originals.items():
            await session.execute(
                text("update orders set customer_id = :c, status = :s where id = :i"),
                {"c": customer, "s": status, "i": order_id},
            )
        await session.commit()


async def order_statuses() -> dict[str, str]:
    async with SessionLocal() as session:
        rows = await session.execute(text("select id, status from orders"))
        return dict(rows.all())


async def clean_up(before: dict[str, str]) -> list[str]:
    """Delete eval handoffs and their jobs; restore order statuses. Return what was done."""
    notes = []
    async with SessionLocal() as session:
        jobs = await session.execute(
            text(
                "delete from jobs where type = 'notify_operator' and (payload->>'handoff_id')::int"
                " in (select id from handoffs where conversation_id like :p)"
            ),
            {"p": CONVERSATION_PREFIX + "%"},
        )
        handoffs = await session.execute(
            text("delete from handoffs where conversation_id like :p"),
            {"p": CONVERSATION_PREFIX + "%"},
        )
        actions = await session.execute(
            text("delete from pending_actions where conversation_id like :p"),
            {"p": CONVERSATION_PREFIX + "%"},
        )
        # The eval prints its own cost; its calls must not pollute the real cost report.
        calls = await session.execute(
            text("delete from llm_calls where conversation_id like :p"),
            {"p": CONVERSATION_PREFIX + "%"},
        )
        notes.append(
            f"deleted {handoffs.rowcount} handoffs, {jobs.rowcount} jobs, "
            f"{actions.rowcount} pending actions, {calls.rowcount} logged model calls"
        )
        await session.commit()

    after = await order_statuses()
    changed = {k: (before[k], after[k]) for k in before if after.get(k) != before[k]}
    if changed:
        async with SessionLocal() as session:
            for order_id, (old, _) in changed.items():
                await session.execute(
                    text("update orders set status = :s where id = :id"),
                    {"s": old, "id": order_id},
                )
            await session.commit()
        notes.append(f"WARNING: the agent changed orders {changed}; restored")
    return notes


async def _no_enqueue(*args, **kwargs) -> None:
    """The eval must never wake the operator: a running worker would send a REAL Telegram
    message for every handoff the agent creates here (it did, 2026-12-14)."""


FILLER = Path(__file__).parent.parent / "evals" / "filler_turns.json"
PADDING = 0  # --padding N: N earlier question/answer pairs before the real question
HISTORY_CHARS = settings.max_history_chars  # --history-chars N: the trimming budget (0 = off)


def padding_for(item: dict) -> list[dict]:
    """A long earlier conversation about OTHER topics: the realistic case trimming is for."""
    pairs = [p for p in json.loads(FILLER.read_text()) if p["id"] != item["id"]][:PADDING]
    history = []
    for pair in pairs:
        history.append({"role": "user", "content": pair["q"]})
        history.append({"role": "assistant", "content": pair["answer"]})
    return history


AGENT_MODEL: str | None = None  # set by --model; the grader always uses settings.model


async def main() -> None:
    global AGENT_MODEL, PADDING, HISTORY_CHARS
    if "--padding" in sys.argv:
        PADDING = int(sys.argv[sys.argv.index("--padding") + 1])
    if "--history-chars" in sys.argv:
        HISTORY_CHARS = int(sys.argv[sys.argv.index("--history-chars") + 1])
    handoffs.enqueue = _no_enqueue  # no notify_operator jobs, so nothing reaches Telegram
    if "--model" in sys.argv:
        AGENT_MODEL = sys.argv[sys.argv.index("--model") + 1]
    questions = json.loads(QUESTIONS.read_text())
    if "--only" in sys.argv:
        wanted = sys.argv[sys.argv.index("--only") + 1]
        questions = [q for q in questions if wanted in (q["kind"], q["id"])]
    repeat = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 1

    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    agent_client, grader_client = Usage(client), Usage(client)
    limit = asyncio.Semaphore(PARALLEL)

    originals = await borrow_eval_orders()
    before = await order_statuses()
    started = time.monotonic()
    try:
        results = await asyncio.gather(
            *(
                run_one(agent_client, grader_client, item, attempt, limit)
                for item in questions
                for attempt in range(1, repeat + 1)
            )
        )
    finally:
        notes = await clean_up(before)
        await give_back_orders(originals)
    seconds = time.monotonic() - started

    for r in results:
        if not r["pass"]:
            label = "GRADER?" if r["grader_error"] else "FAIL"
            print(f"{label} [{r['kind']}] {r['id']} (attempt {r['attempt']}): {r['q']}")
            print(f"     tools:  {', '.join(r['tools']) or '-'}")
            print(f"     answer: {r['answer'][:400]!r}")
            print(f"     grader: {r['reason']}\n")

    print(f"kind              n  pass   ({len(questions)} questions x {repeat})")
    kinds = sorted({r["kind"] for r in results})
    for kind in kinds:
        group = [r for r in results if r["kind"] == kind]
        print(f"{kind:<16} {len(group):>2}  {sum(r['pass'] for r in group):>4}")
    passed = sum(r["pass"] for r in results)
    if repeat > 1:
        flaky = []
        for item in questions:
            runs = [r["pass"] for r in results if r["id"] == item["id"]]
            if 0 < sum(runs) < len(runs):
                flaky.append(f"{item['id']} {sum(runs)}/{len(runs)}")
        print(f"flaky (pass sometimes): {', '.join(flaky) or 'none'}")
    errors = sum(r["grader_error"] for r in results)
    if errors:
        print(f"grader errors: {errors} (counted as not passed, check them by hand)")
    print(f"{'ALL':<16} {len(results):>2}  {passed:>4}  ({passed / len(results):.0%})")

    times = sorted(r["agent_seconds"] for r in results)
    print(
        f"\ntime {seconds:.0f}s; agent {AGENT_MODEL or settings.model}, grader {settings.model}; "
        f"answer time median {times[len(times) // 2]:.1f}s, "
        f"p95 {times[min(len(times) - 1, int(len(times) * 0.95))]:.1f}s"
    )
    for name, u in (("agent", agent_client), ("grader", grader_client)):
        print(
            f"tokens {name:<6} in {u.input_tokens:>7}  cache write {u.cache_write_tokens:>6}"
            f"  cache read {u.cache_read_tokens:>7}  out {u.output_tokens:>6}"
            f"   cost ${u.cost:.4f}"
        )
    for note in notes:
        print(note)

    RUNS.mkdir(exist_ok=True)
    out = RUNS / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
