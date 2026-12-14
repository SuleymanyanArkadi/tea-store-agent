"""What every model call costs: prices, the cost formula, and the log table.

Prices are USD per million tokens, copied from the Anthropic pricing page (checked
2026-12-14). A model that is not listed gets cost None: a wrong guess would be worse
than an honest blank. Only the 5-minute cache write price is listed because we only
use the default 5-minute cache.
"""

import logging
from dataclasses import dataclass

from app.db import SessionLocal
from app.models import LlmCall

logger = logging.getLogger(__name__)

LONG_PROMPT = 100_000  # above this many input tokens Haiku 5.5 costs more (see "long")


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_write: float  # 5-minute cache write: 1.25x input
    cache_read: float  # 0.1x input


# model -> (price for prompts up to LONG_PROMPT tokens, price above it)
PRICES: dict[str, tuple[Price, Price]] = {
    "claude-haiku-5-5": (Price(0.10, 0.50, 0.125, 0.01), Price(0.50, 2.50, 0.625, 0.05)),
    # Sonnet and Opus 5.5 have one flat price for the whole 1M context (cache reads 0.05x).
    "claude-sonnet-5-5": (Price(2, 10, 2.5, 0.10),) * 2,
    "claude-opus-5-5": (Price(4, 20, 5, 0.20),) * 2,
}


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_write: int, cache_read: int
) -> float | None:
    """Cost of one call. `input_tokens` are only the tokens NOT read from / written to cache."""
    if model not in PRICES:
        return None
    short, long = PRICES[model]
    prompt_length = input_tokens + cache_write + cache_read
    price = long if prompt_length > LONG_PROMPT else short
    return (
        input_tokens * price.input
        + output_tokens * price.output
        + cache_write * price.cache_write
        + cache_read * price.cache_read
    ) / 1_000_000


def tokens_of(usage) -> tuple[int, int, int, int]:
    """(input, output, cache_write, cache_read) from an SDK usage object; None counts as 0."""
    return (
        usage.input_tokens or 0,
        usage.output_tokens or 0,
        getattr(usage, "cache_creation_input_tokens", 0) or 0,
        getattr(usage, "cache_read_input_tokens", 0) or 0,
    )


async def record_call(
    *,
    request_id: str,
    customer_id: str,
    conversation_id: str,
    model: str,
    step: int,
    usage,
    latency_ms: int,
) -> None:
    """Write one row. A failure here must never break the customer's chat: log and go on."""
    try:
        tokens = tokens_of(usage)
        async with SessionLocal() as session:
            session.add(
                LlmCall(
                    request_id=request_id,
                    customer_id=customer_id,
                    conversation_id=conversation_id,
                    model=model,
                    step=step,
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                    cache_write_tokens=tokens[2],
                    cache_read_tokens=tokens[3],
                    cost_usd=cost_usd(model, *tokens),
                    latency_ms=latency_ms,
                )
            )
            await session.commit()
    except Exception:
        logger.exception("could not record the model call")
