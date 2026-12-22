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
    wa_template_name: str = "flatops_login_otp"
    wa_template_lang: str = "en"
    wa_app_secret: str = ""
    wa_verify_token: str = ""
    wa_timeout_seconds: float = 4.0

    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    allowed_country_codes: Annotated[list[str], NoDecode] = ["+91"]

    @field_validator("cors_origins", "allowed_country_codes", mode="before")
    @classmethod
    def split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @property
    def supabase_issuer(self) -> str:
        return f"{self.supabase_url.rstrip('/')}/auth/v1"

    @property
    def supabase_jwks_url(self) -> str:
        return f"{self.supabase_issuer}/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()
