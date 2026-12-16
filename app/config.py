from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    model: str = "claude-haiku-5-5"
    api_key: str = ""  # the key CLIENTS of our API must send in the X-API-Key header
    admin_key: str = ""  # the key for managing documents and jobs (NOT the one the bot uses)
    database_url: str = "postgresql+asyncpg://tea:tea_dev@127.0.0.1:5432/tea"
    human_mode_hours: int = 24  # an open handoff silences the agent this long, then it expires
    daily_message_limit: int = 30  # messages per customer per UTC day; 0 means no limit
    # The model sees at most about this many characters of history (about 3.5 chars per
    # token, 1 token of history costs money on every call). The database keeps everything.
    # 0 turns trimming off.
    max_history_chars: int = 60_000
    telegram_bot_token: str = ""  # from @BotFather
    operator_chat_id: int = 0  # the Telegram chat where handoffs are sent
    shop_name: str = "Leaf & Cup"  # shown to customers above a human reply
    api_url: str = "http://127.0.0.1:8000"  # the bot talks to our API, like any other client


settings = Settings()
