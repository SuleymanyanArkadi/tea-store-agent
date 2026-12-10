from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    model: str = "claude-haiku-5-5"
    api_key: str = ""  # the key CLIENTS of our API must send in the X-API-Key header
    admin_key: str = ""  # the key for managing documents and jobs (NOT the one the bot uses)
    database_url: str = "postgresql+asyncpg://tea:tea_dev@127.0.0.1:5432/tea"


settings = Settings()
