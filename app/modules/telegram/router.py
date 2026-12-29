import hmac
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession
from app.modules.telegram import service
from app.modules.telegram.client import webhook_secret
from app.modules.telegram.schemas import TelegramLink, TelegramStatus

router = APIRouter(tags=["telegram"])


@router.get("/me/telegram")
async def get_status(user: CurrentUser, db: DbSession) -> TelegramStatus:
    return await service.get_status(db, user)


@router.post("/me/telegram/link")
async def create_link(user: CurrentUser, db: DbSession) -> TelegramLink:
    return await service.create_link(db, user)


@router.delete("/me/telegram", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect(user: CurrentUser, db: DbSession) -> None:
    await service.disconnect(db, user)


@router.post("/webhooks/telegram")
async def receive_webhook(request: Request, db: DbSession) -> dict[str, Any]:
    sent = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not get_settings().telegram_bot_token or not hmac.compare_digest(
        sent.encode(), webhook_secret().encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid secret")
    try:
        update = json.loads(await request.body())
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid JSON")
    reply = await service.handle_update(db, update)
    # Telegram runs a method named in the answer, which saves a call back to it.
    return {"method": "sendMessage", **reply} if reply else {}
