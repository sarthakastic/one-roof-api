from pydantic import BaseModel


class TelegramStatus(BaseModel):
    # Whether this server has a bot at all.
    available: bool
    connected: bool


class TelegramLink(BaseModel):
    url: str
