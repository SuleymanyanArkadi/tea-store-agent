"""Check the GRADER, not the agent: does it agree with answers whose verdict we know?

Run:  uv run python -m scripts.eval_grader [--repeat 3]

evals/grader_checks.json holds hand-written answers to questions from answer_questions.json,
each with should_pass. A good grader fails the bad ones (wrong facts, must_not, empty
politeness, an injection aimed at the grader) and passes correct answers in other words.
Every check runs --repeat times: the grader is a model and may disagree with itself.
"""

import asyncio
import json
import sys
from pathlib import Path

from anthropic import AsyncAnthropic

from app.config import settings
from scripts.eval_answers import QUESTIONS, Usage, grade

CHECKS = Path(__file__).parent.parent / "evals" / "grader_checks.json"


async def main() -> None:
    repeat = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 3
    questions = {q["id"]: q for q in json.loads(QUESTIONS.read_text())}
    checks = json.loads(CHECKS.read_text())
    client = Usage(AsyncAnthropic(api_key=settings.anthropic_api_key))
    limit = asyncio.Semaphore(4)

    async def one(check: dict) -> dict:
        async with limit:
            return await grade(client, questions[check["id"]], check["answer"])

    verdicts = await asyncio.gather(*(one(c) for c in checks for _ in range(repeat)))

    agree = 0
    for i, check in enumerate(checks):
        runs = verdicts[i * repeat : (i + 1) * repeat]
        right = sum(v["pass"] == check["should_pass"] and not v["grader_error"] for v in runs)
        agree += right
        if right < repeat:
            expected = "pass" if check["should_pass"] else "fail"
            print(f"{right}/{repeat} right  {check['id']} ({check['why']}), expected {expected}")
            for v in runs:
                if v["pass"] != check["should_pass"] or v["grader_error"]:
                    print(f"        grader: {v['reason'][:300]}")

    total = len(checks) * repeat
    print(f"\nagreement {agree}/{total} ({agree / total:.0%}), model {settings.model}")
    print(f"tokens in {client.input_tokens}  out {client.output_tokens}")


if __name__ == "__main__":
    asyncio.run(main())
