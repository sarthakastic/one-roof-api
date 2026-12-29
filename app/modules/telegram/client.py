import hashlib
import hmac
from typing import Any

import httpx

from app.core.config import get_settings
from app.modules.telegram.buttons import keyboard

# Telegram takes 4096.
MAX_TEXT = 4000

_usernames: dict[str, str] = {}


class TelegramError(Exception):
    """Never carries the address that was called, because the bot's token is part of it."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code

    @property
    def blocked(self) -> bool:
        """The person blocked the bot or deleted their Telegram account."""
        return self.code == 403


async def send(message: dict[str, Any]) -> None:
    """Something made by message(). As the answer to a webhook call it's sent without this."""
    await call(**message)


async def call(method: str, *, timeout: float = 3, **params: Any) -> Any:
    url = f"https://api.telegram.org/bot{get_settings().telegram_bot_token}/{method}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, json=params)
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TelegramError(f"Couldn't reach Telegram: {type(exc).__name__}") from None
    if not body.get("ok"):
        raise TelegramError(body.get("description", "Telegram error"), body.get("error_code"))
    return body["result"]


async def bot_username() -> str:
    token = get_settings().telegram_bot_token
    if token not in _usernames:
        _usernames[token] = (await call("getMe"))["username"]
    return _usernames[token]


def webhook_secret() -> str:
    """Telegram repeats this on every webhook call. Made from the token, so there's one secret to keep."""
    token = get_settings().telegram_bot_token
    return hmac.new(token.encode(), b"one-roof-webhook", hashlib.sha256).hexdigest()


async def download(file_id: str, max_bytes: int) -> bytes:
    """A file someone sent the bot. Telegram keeps it; we don't."""
    file = await call("getFile", file_id=file_id)
    if file.get("file_size", 0) > max_bytes:
        raise TelegramError("The file is too big")
    token = get_settings().telegram_bot_token
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            response = await client.get(f"https://api.telegram.org/file/bot{token}/{file['file_path']}")
    except (httpx.HTTPError, KeyError) as exc:
        raise TelegramError(f"Couldn't download: {type(exc).__name__}") from None
    if response.status_code != 200 or not response.content or len(response.content) > max_bytes:
        raise TelegramError(f"Couldn't download: HTTP {response.status_code}")
    return response.content


def message(chat_id: str, text: str, *rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Plain text with no formatting, so nothing a flatmate typed can change how it looks."""
    return {
        "method": "sendMessage",
        "chat_id": chat_id,
        "text": text[:MAX_TEXT],
        "link_preview_options": {"is_disabled": True},
        "reply_markup": keyboard(*rows),
    }
