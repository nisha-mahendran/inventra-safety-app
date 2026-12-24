from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    app_base_url: str = "http://127.0.0.1:8000"
    access_token_secret: str | None = None
    scheduler_secret: str | None = None
    telegram_bot_token: str | None = None
    telegram_bot_username: str | None = None
    telegram_webhook_secret: str | None = None
    vercel: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator(
        "supabase_url",
        "supabase_service_role_key",
        "telegram_bot_token",
        "telegram_bot_username",
        "telegram_webhook_secret",
        "access_token_secret",
        "scheduler_secret",
        mode="before",
    )
    @classmethod
    def empty_optional_settings_are_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def validate_supabase_credentials(self) -> "Settings":
        if bool(self.supabase_url) != bool(self.supabase_service_role_key):
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set together"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
