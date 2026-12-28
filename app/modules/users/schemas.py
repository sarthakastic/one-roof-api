import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class WhatsAppStatus(BaseModel):
    verified_at: datetime | None
    opted_in: bool


class MeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    phone: str | None
    email: str | None
    name: str | None
    avatar_url: str | None
    needs_profile: bool
    whatsapp: WhatsAppStatus


class MeUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    avatar_url: HttpUrl | None = None

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = " ".join(value.split())
        return value
