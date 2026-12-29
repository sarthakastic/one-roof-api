import hashlib
import hmac
from typing import Any

import httpx

from app.core.config import get_settings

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


def message(chat_id: str, text: str) -> dict[str, Any]:
    """Plain text with no formatting, so nothing a flatmate typed can change how it looks."""
    params: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "link_preview_options": {"is_disabled": True},
    }
    # Telegram refuses buttons that point to localhost.
    if (site := get_settings().site_url).startswith("https://"):
        params["reply_markup"] = {"inline_keyboard": [[{"text": "Open One Roof", "url": site}]]}
    return params
