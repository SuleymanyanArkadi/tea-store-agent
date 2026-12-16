"""Tests never touch the dev database: they use a separate one, `tea_test`.

This file is imported by pytest BEFORE any test module, so the variable is set before
app.config reads the settings. Create the test database once:
    docker compose exec postgres psql -U tea -d tea -c "create database tea_test"
    DATABASE_URL=postgresql+asyncpg://tea:tea_dev@127.0.0.1:5432/tea_test uv run alembic upgrade head
"""

import os

os.environ["DATABASE_URL"] = "postgresql+asyncpg://tea:tea_dev@127.0.0.1:5432/tea_test"

# Tests must never reach the real Telegram, whatever .env holds: a private operator chat means
# no topics are ever created, and a fake token cannot send anything.
os.environ["OPERATOR_CHAT_ID"] = "777"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST"
