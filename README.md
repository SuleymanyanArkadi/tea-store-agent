# tea-store-agent

An AI support agent for an online store, running in Telegram. It answers customers from the
shop's own documents, checks order status, cancels orders only after the customer presses a
button, and hands the conversation to a human operator when it cannot or should not decide.

The demo shop ("Leaf & Cup") is made up and sells tea. The parts that matter for a real shop
(knowledge base, order tools, human handoff, cost control, quality checks) do not depend on
what is sold.

![Demo: cancelling an order with a confirm button, and refusing to show someone else's order](docs/demo.gif)

## What it does

- **Answers from your documents.** Delivery, returns, payment, product details: the agent
  searches the shop's knowledge base and answers from what it finds. If the documents say
  nothing, it says so instead of inventing an answer.
- **Checks orders.** "Where is my order T-1002?" is answered from the database. A customer can
  only see their own orders: identity comes from Telegram, never from the message text.
- **Cancels orders safely.** The model can only *request* a cancellation. Nothing happens until
  the customer presses a "Yes, cancel" button, so a prompt injection cannot cancel anything.
- **Hands over to a human.** Your team gets a notification in a Telegram group and answers by
  just writing there; `/close` ends the case. While a human is on the case the agent stays
  silent. In a group with Topics every case gets its own topic, so the group stays tidy.
- **Keeps several conversations per customer** (`/new`, `/chats`), with quick-question buttons.
- **Controls its cost.** Every model call is logged with tokens and price, prompts are cached,
  long histories are trimmed, and each customer has a daily message limit.

## Architecture

```
 Telegram ──► bot ──HTTP──► API (FastAPI) ──► Claude (tools: search docs, order status,
                              │   ▲                     request cancellation, hand over)
                              ▼   │
                           PostgreSQL ◄── worker (background jobs: operator notifications,
                       orders, documents,                document ingestion)
                       conversations, jobs,
                       cost log
```

- **API** (`app/main.py`): `/chat` and the rest. The bot is only one client, so a website
  widget or WhatsApp could use the same API.
- **Worker** (`app/worker.py`): a job queue on plain PostgreSQL (`FOR UPDATE SKIP LOCKED`).
  Failed jobs are retried with exponential backoff, so a Telegram outage does not lose
  operator notifications.
- **Bot** (`app/bot.py`): aiogram, long polling (no public URL or HTTPS needed).
- **Search**: PostgreSQL full-text search. No vector database to run.

## Quick start (Docker)

You need Docker, an [Anthropic API key](https://console.anthropic.com/), a Telegram bot token
from [@BotFather](https://t.me/BotFather), and your own Telegram user id (message
[@userinfobot](https://t.me/userinfobot)).

```bash
cp .env.example .env
# edit .env: ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, OPERATOR_CHAT_ID (your Telegram id),
# and two random secrets for API_KEY and ADMIN_KEY, e.g. from:  openssl rand -hex 24
echo "DEMO_CUSTOMER_ID=tg-<your Telegram id>" >> .env   # so the demo orders are yours

docker compose up -d --build
```

This starts PostgreSQL, applies the migrations, loads the knowledge base and the demo orders
(a one-off `setup` container), then starts the API, the worker and the bot. Write to your bot:

> Where is my order T-1002?  
> Please cancel T-1004.  
> I want to talk to a real person.

Useful commands:

```bash
docker compose logs -f bot worker api    # what is happening
docker compose ps                        # all services should be Up / healthy
docker compose down                      # stop (data stays); add -v to also delete the database
```

The API listens on `127.0.0.1:8000` only. If the ports are taken, set `API_PORT` and
`POSTGRES_PORT` in `.env`.

## Configuration

All settings are environment variables (`.env`):

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key |
| `MODEL` | Model name, default `claude-haiku-5-5` |
| `API_KEY` | Key clients of the API send in `X-API-Key` |
| `ADMIN_KEY` | Key for admin endpoints (documents, handoffs); the bot does not use it |
| `TELEGRAM_BOT_TOKEN` | From @BotFather |
| `OPERATOR_CHAT_ID` | Telegram chat that receives handoffs: your user id, or a support group's id (negative, see below) |
| `DAILY_MESSAGE_LIMIT` | Messages per customer per UTC day, `0` = no limit (default 30) |
| `MAX_HISTORY_CHARS` | How much of a long conversation the model sees (default 60000) |
| `DEMO_CUSTOMER_ID` | Customer who owns the demo orders, `tg-<telegram id>` |

## Operator group (recommended)

Handoffs can go to your own chat, but a group scales to a team and keeps every case apart:

1. Create a private Telegram group, add your teammates and the bot.
2. In the group settings turn **Topics** on, and make the bot an **admin** with the right to
   *Manage topics* (it also needs admin rights to see the team's messages).
3. Write `/chatid` in the group: the bot answers with its id (a negative number). Put it in
   `.env` as `OPERATOR_CHAT_ID=-100...` and run `docker compose up -d`.

Now every customer who asks for a human gets a topic named `#82 tg-100`. Anyone in the group
answers by writing in the topic (no command needed); the customer's next messages appear there
too. `/close` in the topic ends the case, hands the customer back to the bot and closes the
topic (shown as done). Without Topics the group still works: use `/reply <number> <text>` and
`/close <number>`. Everyone in the group can answer, so keep it to your team.

## Using it with your own shop

- **Knowledge base:** put Markdown files in `knowledge/` (one `##` heading per topic works best)
  and run `docker compose run --rm setup python -m scripts.ingest`, or upload a document to a
  running system with `POST /documents` (admin key); no restart needed.
- **Orders:** the demo reads the `orders` table. Connecting a real shop means replacing
  `app/orders.py` with calls to its order system.
- **Tone and rules:** the system prompt is `SYSTEM_PROMPT` in `app/agent.py`.

## Quality and cost

Quality is measured, not guessed. `evals/answer_questions.json` holds 34 customer questions
with the expected facts and a "must not say" line each: knowledge, orders, catalog, unknown
topics, handoff, and attacks (foreign orders, prompt injection, fake confirmations, prompt
leak). A grader model checks each answer; the grader itself is checked against hand-written
good and bad answers (`scripts/eval_grader.py`).

```bash
uv run python -m scripts.eval_answers --repeat 3
```

Result on `claude-haiku-5-5` (34 questions × 3 runs): **102 of 102 answers correct**, about
**$0.0003 per answer**, median answer time 2.8 s. A stronger model (Sonnet) scored 100% but
costs about 15 times more, so the cheap model stays. Prompt caching cut the agent's cost by
58% in the same test, and trimming the history cut a very long conversation's cost by 38%
without a drop in quality.

Honest limits of these numbers: the questions were written by the developer, the grader is
the same model family as the agent, the runs happen in a burst (a warm cache; with little
traffic the cache cools down after 5 minutes), and "0 failures" never means "0% failure
rate". Treat them as a regression test and a cost estimate, not a guarantee.

Real costs from your own traffic: `uv run python -m scripts.cost_report`.

## Security design

- The customer id comes from Telegram (`from_user.id`), which a user cannot fake.
- API endpoints require a key; admin endpoints use a different key.
- Tools check ownership in code; the prompt is not the only defence.
- Writes (cancelling an order) need a button press, are single-use, expire in 15 minutes and
  run in one transaction with a row lock, so a double click or a race cannot cancel twice.
- Secrets live in `.env`, which is never committed; the repository is scanned with gitleaks.

## Development

```bash
uv sync
docker compose up -d postgres
uv run alembic upgrade head
uv run python -m scripts.ingest && uv run python -m scripts.seed_demo
uv run uvicorn app.main:app --port 8000      # API
uv run python -m app.worker                  # worker
uv run python -m app.bot                     # bot
```

Tests (166) use a separate database, `tea_test`; the setup is described at the top of
`tests/conftest.py`. Run `uv run pytest -q`. Run the API smoke check with
`scripts/smoke.sh`. Migrations are Alembic (`uv run alembic revision --autogenerate`).

## Known limitations

- Handoffs have no assignment: everyone in the operator group sees all of them (no "who takes
  this one"). Topics left open for 24 hours are not closed automatically.
- The catalog is stored as documents, so prices and stock are not calculated (a question like
  "the cheapest green tea" is not answered reliably). A real shop should expose a product
  table to the agent.
- The knowledge search is keyword-based; it has no relevance threshold.
- Operator notifications are delivered at least once: in a rare failure the operator may get
  one twice.
- Channels without buttons receive pending cancellations in the `actions` field of `/chat` and
  must show a confirm button themselves.
- Long conversations are trimmed without a summary: the agent does not remember what is
  outside its window.
