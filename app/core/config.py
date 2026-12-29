from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from typing import Annotated


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str

    supabase_url: str
    supabase_jwt_audience: str = "authenticated"
    send_sms_hook_secret: str

    wa_graph_version: str = "v23.0"
    wa_phone_number_id: str = ""
    wa_access_token: str = ""
    # Only the setup script uses this, to create and look up the template.
    wa_business_account_id: str = ""
    wa_template_name: str = "flatops_login_otp"
    wa_template_lang: str = "en"
    wa_app_secret: str = ""
    wa_verify_token: str = ""
    wa_timeout_seconds: float = 4.0

    # Quick add, the assistant and voice. Empty turns them off.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    ai_timeout_seconds: float = 7.0
    # Per person, over 24 hours.
    ai_daily_limit: int = 30
    ai_assistant_daily_limit: int = 40
    ai_voice_daily_limit: int = 40

    # From @BotFather. Empty turns Telegram off.
    telegram_bot_token: str = ""

    # Only used to remove someone's login when they delete their account.
    supabase_secret_key: str = ""

    # The interactive docs at /docs. Keep off in production.
    show_api_docs: bool = False
    # Per address, across the whole API. Flatmates on one wifi share an address.
    requests_per_minute: int = 300
    # History entries one person can add over 24 hours, across all their flats.
    daily_change_limit: int = 300
    # Sample flats made over 24 hours, for people trying One Roof without logging in.
    demo_daily_limit: int = 100
    # Changes one of them can make, and how often they can use each AI feature, over 24 hours.
    demo_change_limit: int = 60
    demo_ai_limit: int = 5
    # All of them together, so the demo can't use up the AI the real flats share.
    demo_ai_total_limit: int = 80
    # Behind a proxy, the header it sets to the visitor's address. Must be one visitors can't fake.
    client_ip_header: str = ""

    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    allowed_country_codes: Annotated[list[str], NoDecode] = ["+91"]

    @field_validator("cors_origins", "allowed_country_codes", mode="before")
    @classmethod
    def split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def site_url(self) -> str:
        """The website: the first address allowed to call the API."""
        return self.cors_origins[0] if self.cors_origins else ""

    @property
    def supabase_issuer(self) -> str:
        return f"{self.supabase_url.rstrip('/')}/auth/v1"

    @property
    def supabase_jwks_url(self) -> str:
        return f"{self.supabase_issuer}/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()
